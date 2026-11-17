"""EXSTNGIMPL-313: the DSCR mortgage aggregate, end to end.

There was no level-5 test covering UserFinancialStatus at all, which is why a
double-counted mortgage reached production and stayed there. Two separate
double-counts lived on this path:

1. `dscr_combined_mortgage_balance` added `mortgageOverallBalance` (the SUM of
   the client's mortgage tradelines) to `mortgageHighestBalance` (the MAX of
   that same set), labelling them primary and investment. A client with one
   mortgage had it counted twice.
2. `UserFinancialStatus` then seeded `_mortgage_balance` from that combined
   value -- which already includes `secondMortgageBalance` -- and added
   `secondMortgageBalance` a second time.

The fixture is the production DSCR test client Alexey audited on 2026-08-27:
one $291,687 mortgage at 2.75% with a $1,499 payment, $92,752 of revolving
debt paying $1,881/mo, against a $465,000 home. The portal showed $583,374 of
mortgage and $6,716/mo of leftover debt -- the latter 3.6x the client's entire
non-mortgage payment, which is how the bug was spotted.

The dollar assertions below are chosen to be rate-independent: new_loan_amount
depends only on the 1.04 cash-out closing-cost factor and the 0.8 DSCR LTV cap,
so they hold under the suite's pinned 5.75% base rate and in production alike.
"""

from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from sales_app.services import VA_FUNDING_FEE_IRRRL
from sales_app.services import LEVEL_IRRRL, UserFinancialStatus
from sales_app.tests.test_services import (
    _mock_user_financial_status_db_dependencies,
)


def _dscr_client_data():
    """The level-5 client from the EXSTNGIMPL-313 audit.

    Index map is documented in test_services.py near line 1841.
    """
    data = [0] * 53
    data[0] = 313313
    data[1] = "Dscr"
    data[2] = "TestClient"
    data[4] = "dscr313@example.com"
    data[6] = "197501"
    data[11] = 720
    data[12] = 1
    data[13] = 313313
    data[15] = 465000  # homeMarketValue
    data[16] = 400000  # purchasePrice
    data[17] = 4111.91  # propertyTaxes
    data[18] = "202001"
    data[20] = 0  # monthlyPayment (0 -> no db clamp)
    data[21] = 92752  # currentBalances
    data[22] = 92752  # nonMortgageHelocBalances (db non-mortgage)
    data[23] = 291687  # mortgageOverallBalance -- SUM of tradelines
    data[24] = 300000  # originalLoanAmount
    data[26] = 291687  # mortgageHighestBalance -- MAX of the SAME tradeline
    data[27] = 1499  # mortgageMonthlyPayment -- SUM
    data[28] = 1499  # mortgageHighestPayment -- MAX of the same
    data[29] = "20200115"
    data[31] = 2.75  # mortgageCurrentRate
    data[32] = 360  # mortgageTermLength
    data[34] = 92752  # revolvingDebt
    data[35] = 1881  # revolvingDebtMonthlyPayment
    data[36] = 0
    data[48] = 360
    data[50] = 5  # LEVEL_DSCR
    data[51] = 1500
    return data


class TestDscrMortgageIsNotDoubleCounted(SimpleTestCase):
    def test_one_mortgage_is_counted_once(self):
        with _mock_user_financial_status_db_dependencies():
            ufs = UserFinancialStatus(_dscr_client_data())
        self.assertEqual(ufs.client_level, 5)
        # Was $583,374 / $2,998 -- the same loan twice.
        self.assertAlmostEqual(ufs._mortgage_balance, 291687.0, places=2)
        self.assertAlmostEqual(ufs._mortgage_payment, 1499.0, places=2)

    def test_total_current_balance_is_not_inflated(self):
        with _mock_user_financial_status_db_dependencies():
            ufs = UserFinancialStatus(_dscr_client_data())
        # Was $676,126: $291,687 of phantom mortgage on top of the real total.
        self.assertAlmostEqual(ufs.total_current_balance, 384439.0, places=2)

    def test_leftover_debt_reconciles_to_the_real_mortgage(self):
        """$384,439 - (0.8 x $465,000) / 1.04 = $26,746.69 of stranded debt.

        Was $27,816.56 (debt x 1.04 - cap) until 2026-10-26: unfunded debt
        carries no closing-cost uplift.

        The doubled figure gave $331,171, and a leftover payment of $6,716/mo
        against a client whose entire non-mortgage payment is $1,881.
        """
        with _mock_user_financial_status_db_dependencies():
            ufs = UserFinancialStatus(_dscr_client_data())
        self.assertAlmostEqual(ufs.leftover_debt, 26746.69, places=2)
        self.assertAlmostEqual(ufs.leftover_payment, 542.42, delta=1.0)
        self.assertLess(
            ufs.leftover_payment,
            ufs.total_non_mortgage_payment,
            msg="leftover payment cannot exceed the payment it is a fraction of",
        )

    def test_second_mortgage_is_added_once_not_twice(self):
        """services.py used to add secondMortgageBalance on top of a combined
        value that already contained it. The audited client had no second
        mortgage, so this went unnoticed."""
        with _mock_user_financial_status_db_dependencies():
            ufs = UserFinancialStatus(
                _dscr_client_data(),
                second_mortgage_balance=25000,
                second_mortgage_monthly_payment=200,
            )
        # Was $341,687 / $1,899 (the second mortgage twice, on top of the
        # doubled first mortgage it was already inflating).
        self.assertAlmostEqual(ufs._mortgage_balance, 316687.0, places=2)
        self.assertAlmostEqual(ufs._mortgage_payment, 1699.0, places=2)

    def test_no_investment_mortgage_figure_is_exported(self):
        with _mock_user_financial_status_db_dependencies():
            ufs = UserFinancialStatus(_dscr_client_data())
        financial = ufs.to_dict()["financialData"]
        self.assertTrue(financial["isDscrClient"])
        self.assertAlmostEqual(financial["primaryMortgageBalance"], 291687.0, places=2)
        self.assertAlmostEqual(financial["combinedMortgageBalance"], 291687.0, places=2)
        self.assertNotIn("investmentMortgageBalance", financial)
        self.assertNotIn("investmentMortgagePayment", financial)


class TestTheOverviewPanelIsInternallyConsistent(SimpleTestCase):
    """EXSTNGIMPL-333 acceptance criteria for the rest of the overview panel.

    The double-count did not touch every figure equally, and that unevenness is
    what made it visible: "Annual Write off Now" read the single mortgage while
    the payment figures read two. Locking both ends here means a future
    regression cannot reintroduce the split silently.
    """

    def _calc(self, data=None):
        with _mock_user_financial_status_db_dependencies():
            ufs = UserFinancialStatus(data or _dscr_client_data())
        return ufs.to_dict()["calculatedData"]

    def test_annual_write_off_still_counts_one_mortgage(self):
        """The control: $291,687 x 2.75% + $4,111.91 of tax = $12,133.30.

        This figure was ALREADY correct before the fix -- it read
        mortgageOverallBalance alone. It is asserted because it must not move:
        if a change ever makes it $24,266, the phantom mortgage is back.
        """
        self.assertAlmostEqual(
            self._calc()["currentYearlyTaxBenefit"], 12133.30, places=2
        )

    def test_blended_rate_is_not_diluted_by_a_phantom_mortgage(self):
        """Was 3.54%: interest came from one mortgage while the principal was
        the doubled total, so the phantom balance dragged the rate down.

        Rate-independent -- the blend is over the client's EXISTING debts (the
        2.75% mortgage and the 22% revolving), never the GoodLoan offer rate.
        """
        blended = self._calc()["currentBlendedRate"]
        self.assertAlmostEqual(blended, 0.08084, places=4)
        self.assertGreater(
            blended,
            0.0354,
            msg="blended rate is back at its diluted, phantom-mortgage value",
        )

    def test_rate_reduction_is_positive(self):
        """ "Rate Reduction" renders in a green benefit card. Pre-fix the
        understated blend sat BELOW the GoodLoan effective rate, so the card
        showed -0.20% -- a loss, styled as a win.
        """
        calc = self._calc()
        blended_pct = calc["currentBlendedRate"] * 100
        effective_pct = calc["effectiveRateWithGoodLoan"] * 100
        self.assertGreater(
            blended_pct,
            effective_pct,
            msg="GoodLoan rate exceeds the blended rate; the green card is a loss",
        )
        # Was 3.206 until EXSTNGIMPL-329 widened the leftover-debt gate from
        # `client_level == 1` to `!= LEVEL_IRRRL`. DSCR now counts the $564.12
        # of debt the 80% cap leaves behind, so less monthly saving is applied
        # as prepayment into the savings-applied amortisation and the effective
        # rate rises: measured 4.8780% -> 5.5710% on this fixture, against the
        # same 8.0840% blend. The gap narrowing is the intended consequence,
        # not a regression -- the assertion above, which is the one carrying
        # the meaning, still holds.
        #
        # 2.513 -> 3.986 with ISA-05: the savings-applied amortisation charged
        # interest on the scheduled balance, not the one owed. $372,000 at
        # 5.75% with $352.35/month extra pays off in 257 months with
        # $274,961.17 of interest (closed-form annuity payoff), so the
        # effective rate falls from 5.571% to 4.098% against the same 8.084%.
        #
        # 3.986 -> 4.053 on 2026-10-26: the leftover drops by its 4% uplift
        # ($27,816.56 -> $26,746.69), so more monthly saving is prepaid.
        self.assertAlmostEqual(blended_pct - effective_pct, 4.053, places=2)

    def test_payment_reduction_follows_the_undoubled_payment(self):
        """Payment Reduction is derived from the undoubled $3,380 payment.

        The audit put this at $499.56 against the portal's $1,998.56, but that
        figure is NOT asserted: it is the one acceptance-criteria number that
        moves with the GoodLoan offer rate, and the suite pins a 5.75% base
        rate while production was quoting something else. What is
        rate-independent -- and what the bug actually broke -- is that the
        reduction is derived from the undoubled $3,380 payment rather than the
        phantom $4,879.

        Asserted against totalLiabilityPayment, which is the figure the
        reduction is actually computed from. EXSTNGIMPL-377 has since made
        newTotalPaymentGoodLoan equal to it, so the two forms agree again --
        this one stays pinned to the source rather than the alias, so it keeps
        testing the derivation if the alias ever moves.
        """
        calc = self._calc()
        self.assertAlmostEqual(calc["totalMonthlyPayment"], 3380.0, places=2)
        self.assertAlmostEqual(
            calc["paymentReduction"],
            calc["totalMonthlyPayment"] - calc["totalLiabilityPayment"],
            places=2,
        )
        self.assertLess(
            calc["paymentReduction"],
            1998.56,
            msg="payment reduction is back at its 4x-inflated value",
        )

    def test_the_breakdown_keeps_a_mortgage_only_figure(self):
        """EXSTNGIMPL-377's trap. The client PDF prints "Amount Going Towards
        Mortgage" against the new payment and "Consumer Debt" against
        leftoverPayment. Making newTotalPaymentGoodLoan the total without
        giving that row its own figure would have counted the leftover twice,
        in front of the borrower."""
        calc = self._calc()
        self.assertAlmostEqual(
            calc["newTotalPaymentGoodLoan"],
            calc["newMortgagePaymentGoodLoan"] + max(calc["leftoverPayment"], 0),
            places=2,
        )

    def test_the_mortgage_figure_excludes_the_leftover(self):
        """The control: if the two keys were the same the test above passes on
        a client with no leftover and proves nothing."""
        calc = self._calc()
        self.assertGreater(calc["leftoverPayment"], 0, "fixture must have leftover")
        self.assertLess(
            calc["newMortgagePaymentGoodLoan"], calc["newTotalPaymentGoodLoan"]
        )

    def test_an_irrrl_total_contains_the_debt_still_owed(self):
        """Review on EXSTNGIMPL-377 pinned the opposite: an IRRRL total left the
        leftover out and user_detail.html said "+ $X debt not included". Since
        ISA-07 an IRRRL's leftover is the debt its skipped payments do not pay
        off, and the total contains it like every other product's, so the
        panel reads "includes".

        The level is what decides it, so the same fixture is run at both."""
        data = _dscr_client_data()
        data[50] = LEVEL_IRRRL
        irrrl = self._calc(data)

        self.assertGreater(
            irrrl["leftoverPayment"], 0, "fixture must leave a remainder"
        )
        self.assertAlmostEqual(
            irrrl["newTotalPaymentGoodLoan"],
            irrrl["newMortgagePaymentGoodLoan"] + irrrl["leftoverPayment"],
            places=2,
        )
        self.assertAlmostEqual(
            irrrl["leftoverPayment"], irrrl["irrrlPaymentStillOwed"], places=2
        )

    def test_a_capped_product_total_does_contain_it(self):
        """The control for the test above: without it, an IRRRL assertion
        passes on a client that never had a leftover in the total anyway."""
        capped = self._calc()
        self.assertGreater(capped["leftoverPayment"], 0)
        self.assertAlmostEqual(
            capped["newTotalPaymentGoodLoan"],
            capped["newMortgagePaymentGoodLoan"] + capped["leftoverPayment"],
            places=2,
        )

    def test_the_card_reconciles(self):
        """The three figures the panel PRINTS must subtract correctly.

        EXSTNGIMPL-377, now fixed. This was an expectedFailure pinning a real
        bug: Current $3,380.00 minus New $2,638.55 is $741.45 while the card
        showed a $177.33 reduction, out by exactly max(leftover_payment, 0),
        on both user_detail.html and the client-facing PDF.

        newTotalPaymentGoodLoan read total_new_payment_with_escrow, which
        EXCLUDES the leftover, while paymentReduction derives from
        total_new_liability_payment, which includes it. It is the total now,
        so the two share a base.

        Promoted from expectedFailure deliberately, as that marking said to
        do: an unexpected success fails the suite, which is what forced this.
        """
        calc = self._calc()
        self.assertAlmostEqual(
            calc["paymentReduction"],
            calc["totalMonthlyPayment"] - calc["newTotalPaymentGoodLoan"],
            places=2,
        )


class TestNoPhantomInvestmentRowInTheTemplates(SimpleTestCase):
    """The Investment Mortgage row must never read the MAX fields again.

    The 313 bug was not the row, it was its source:
    investmentMortgageBalance/Payment were copies of
    mortgageHighestBalance/Payment -- a MAX over the same tradelines the
    primary row SUMs -- so a client with one mortgage saw that mortgage
    printed twice under two different headings.

    EXSTNGIMPL-303 brings the row back deliberately, fed from the
    per-property source (dscr_record.mortgage_investment). So the test no
    longer bans the label; it bans the fields, and pins what the row is
    allowed to read. Source-level checks, same approach as
    test_provenance_dot_alignment: no DB, no fixtures.
    """

    #: Fields that are a MAX over the tradelines the primary row sums.
    FORBIDDEN_SOURCES = (
        "investmentMortgageBalance",
        "investmentMortgagePayment",
        "mortgageHighestBalance",
        "mortgageHighestPayment",
    )

    def _source(self, name):
        return (Path(settings.BASE_DIR) / "templates" / name).read_text(
            encoding="utf-8"
        )

    def test_user_detail_never_reads_the_max_mortgage_fields(self):
        """The fields, not the label. These are what made the figure wrong."""
        source = self._source("user_detail.html")
        for field in ("investmentMortgageBalance", "investmentMortgagePayment"):
            with self.subTest(field=field):
                self.assertNotIn(field, source)

    def test_the_investment_mortgage_row_is_fed_only_by_the_record(self):
        """EXSTNGIMPL-303 restored the row. This pins where it may read from.

        Scoped to the row itself, so the assertion is about that row rather
        than about the page: a MAX field reintroduced anywhere in this <tr>
        fails here even though the page as a whole may legitimately mention
        the primary mortgage elsewhere.
        """
        source = self._source("user_detail.html")
        label = source.index("<td>Investment Mortgage</td>")
        row = source[source.rindex("<tr", 0, label) : source.index("</tr>", label)]

        self.assertIn("dscr_record.mortgage_investment.balance", row)
        self.assertIn("dscr_record.mortgage_investment.payment", row)
        for field in self.FORBIDDEN_SOURCES:
            with self.subTest(field=field):
                self.assertNotIn(field, row)

    def test_no_template_labels_the_highest_mortgage_as_an_investment(self):
        """user_edit and add_new_client relabelled the Mortgage Highest fields
        as "Investment Mortgage" for DSCR clients. That label is the fiction
        the whole bug rests on -- a MAX over the same tradelines is not a
        separate property."""
        for name in ("user_edit.html", "add_new_client.html"):
            with self.subTest(template=name):
                self.assertNotIn("Investment Mortgage", self._source(name))


class TestNonDscrLevelsAreUnaffected(SimpleTestCase):
    """The fix must not move a single number for the other 225,000 clients."""

    def test_irrrl_still_sizes_its_loan_off_the_highest_mortgage(self):
        """EXSTNGIMPL-333: the IRRRL new-loan figure must not move.

        mortgageHighestBalance is NOT dead weight now that DSCR stopped reading
        it -- it is what sizes the IRRRL loan (services.py:2522) and what
        pdf_irrrl.html:257 prints. The tempting follow-up cleanup is to drop the
        field, or to collapse the SUM/MAX block in calculate_soft_pull_totals
        that produces it. Either would silently resize every IRRRL offer, so
        this pins the behaviour with a client whose SUM and MAX genuinely differ.
        """
        data = _dscr_client_data()
        data[50] = 2  # LEVEL_IRRRL
        data[23] = 350000  # mortgageOverallBalance -- SUM of two mortgages
        data[26] = 291687  # mortgageHighestBalance -- MAX, the larger loan
        with _mock_user_financial_status_db_dependencies():
            ufs = UserFinancialStatus(data)
        result = ufs.to_dict()

        self.assertEqual(ufs.client_level, 2)
        # The field pdf_irrrl.html renders, still distinct from the SUM.
        self.assertAlmostEqual(
            float(result["financialData"]["mortgageHighestBalance"]),
            291687.0,
            places=2,
        )
        # IRRRL sizes off the MAX, not the SUM: 291,687 x 1.025 = 298,979.175.
        # That base is what this test exists to pin and it has not moved.
        #
        # EXSTNGIMPL-293 finances the 0.5% IRRRL funding fee on top of it, so
        # the printed loan is base + fee. Asserted as the relationship rather
        # than a new magic number: if the base ever changes, this fails for the
        # reason the test was written, not because a fee moved.
        base = 291687.0 * 1.025
        fee = round(base * VA_FUNDING_FEE_IRRRL, 2)
        self.assertAlmostEqual(result["calculatedData"]["vaFundingFee"], fee, places=2)
        self.assertAlmostEqual(
            result["calculatedData"]["newLoanAmountGoodLoan"], base + fee, places=2
        )
        # ...while the aggregate still uses the SUM, as every non-DSCR level does.
        self.assertAlmostEqual(ufs._mortgage_balance, 350000.0, places=2)

    def test_level_one_mortgage_aggregate_is_unchanged(self):
        data = _dscr_client_data()
        data[50] = 1
        with _mock_user_financial_status_db_dependencies():
            ufs = UserFinancialStatus(data)
        self.assertEqual(ufs.client_level, 1)
        self.assertAlmostEqual(ufs._mortgage_balance, 291687.0, places=2)
        self.assertAlmostEqual(ufs._mortgage_payment, 1499.0, places=2)
