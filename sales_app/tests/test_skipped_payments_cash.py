"""EXSTNGIMPL-311 -- the skipped-payments cash is the client's own figure.

The ticket asks for "2 months of skipped mortgage payments + 4 months of taxes
and insurance", per client, "not a flat number". The Cash Available block on
the soft-pull page already had the row; what it put in it was wrong in two
ways, and both overstated it.

TWO DEFERRED PAYMENTS read total_monthly_payment for every level except
IRRRL -- the mortgage PLUS every consumer debt. Deferring a mortgage defers
the mortgage; the credit cards still want paying. On client 331584 that
printed $44,444 against a $5,323 mortgage, because her $16,899 revolving
payment was counted as cash the refinance frees up.

THE ESCROW TERM was `monthly_escrow * (client_level - 1)` -- arithmetic on a
category. Level names a product (1 VA cash-out, 2 IRRRL, 3 FHA, 5 DSCR,
8 general cash-out), not a quantity, and the multiplier only ever meant "add
escrow for IRRRL", whose payment is P&I and needs it. At level 5 it added four
months of escrow to a two-payment figure; at level 8, seven.

IRRRL was left alone here. ISA-07 has since changed it: its two deferred
payments are two of the payment the client makes today, and that cash is
what pays their other debts off (test_irrrl_skipped_payment_payoff).
"""

from django.test import SimpleTestCase

from sales_app.services import ESCROW_REFUND_MONTHS, build_cash_available_block


def _calculated(**calculated_data):
    base = {
        "personalizedGoodloanRate": 0.075,
        "newLoanAmountGoodLoan": 300000,
        "estimatedMonthlyEscrow": 1000,
        "twoDeferredPayments": 10000,
        "extraCashWithScenario2": None,
    }
    base.update(calculated_data)
    return {
        "financialData": {"homeMarketValue": 350000, "newTermWithGoodloan": 360},
        "calculatedData": base,
    }


class TheTicketsFormulaTests(SimpleTestCase):
    """2 x mortgage payment + 4.5 x monthly taxes/insurance.

    EXSTNGIMPL-311 said four months; Salvador set 4.5 everywhere on
    2026-10-19 (ISA-07), the IRRRL sheet included."""

    def test_four_and_a_half_months_of_escrow_are_refunded(self):
        self.assertEqual(ESCROW_REFUND_MONTHS, 4.5)

    def test_the_refund_is_four_and_a_half_times_the_monthly_escrow(self):
        block = build_cash_available_block(_calculated(estimatedMonthlyEscrow=1500))
        self.assertEqual(block["escrow_refund"], 6750.0)

    def test_the_row_totals_its_own_two_halves(self):
        """It used to prefer cashBenefitDeferredPayment5Escrows, which carries
        FIVE escrows -- so the row showed four months and the total counted
        five, and the block did not add up on screen."""
        block = build_cash_available_block(
            _calculated(cashBenefitDeferredPayment5Escrows=99999)
        )
        self.assertEqual(
            block["deferred_and_escrow"],
            block["deferred_payments"] + block["escrow_refund"],
        )

    def test_the_irrrl_five_escrow_figure_is_ignored_here(self):
        """Same inputs, wildly different 5-escrow value: the block must not
        move. That figure belongs to pdf_irrrl.html."""
        a = build_cash_available_block(
            _calculated(cashBenefitDeferredPayment5Escrows=15000)
        )
        b = build_cash_available_block(
            _calculated(cashBenefitDeferredPayment5Escrows=0)
        )
        self.assertEqual(a["deferred_and_escrow"], b["deferred_and_escrow"])

    def test_it_scales_with_the_client_not_a_flat_number(self):
        """The ticket's first acceptance criterion."""
        small = build_cash_available_block(
            _calculated(twoDeferredPayments=4000, estimatedMonthlyEscrow=200)
        )
        large = build_cash_available_block(
            _calculated(twoDeferredPayments=20000, estimatedMonthlyEscrow=2000)
        )
        self.assertNotEqual(small["deferred_and_escrow"], large["deferred_and_escrow"])
        self.assertEqual(small["deferred_and_escrow"], 4000 + 200 * 4.5)
        self.assertEqual(large["deferred_and_escrow"], 20000 + 2000 * 4.5)

    def test_a_client_with_nothing_recorded_claims_nothing(self):
        block = build_cash_available_block(
            _calculated(twoDeferredPayments=0, estimatedMonthlyEscrow=0)
        )
        self.assertEqual(block["deferred_and_escrow"], 0.0)

    def test_no_calculated_data_yields_an_empty_block(self):
        block = build_cash_available_block(None)
        self.assertEqual(block["deferred_payments"], 0.0)
        self.assertEqual(block["escrow_refund"], 0.0)


class TwoDeferredPaymentsIsTheMortgageTests(SimpleTestCase):
    """The source figure, as the engine computes it.

    Exercised through the arithmetic rather than a full UserFinancialStatus,
    which needs a database row and the whole positional payload; what matters
    is which term feeds it, and that is asserted on the source.
    """

    def _source(self):
        import inspect

        from sales_app.services import UserFinancialStatus

        return inspect.getsource(UserFinancialStatus)

    def test_the_non_irrrl_branch_uses_the_mortgage_payment(self):
        source = self._source()
        self.assertIn(
            "self.two_deferred_payment = float(self._mortgage_payment or 0) * 2", source
        )

    def test_the_non_irrrl_branch_no_longer_uses_the_whole_outlay(self):
        """total_monthly_payment is mortgage + every consumer debt. On 331584
        it made two deferred payments $44,444 against a $5,323 mortgage."""
        source = self._source()
        start = source.index("self.two_deferred_payment")
        block = source[start : start + 400]
        self.assertNotIn("total_monthly_payment", block)

    def test_the_escrow_multiplier_is_no_longer_the_client_level(self):
        """`monthly_escrow * (client_level - 1)` multiplied by a product code:
        four months of escrow for DSCR, seven for the general cash-out."""
        source = self._source()
        self.assertNotIn("self.monthly_escrow * (self.client_level - 1)", source)

    def test_irrrl_counts_each_skipped_payment_once(self):
        """ISA-07. IRRRL read (current_mortgage_payment + escrow) * 2, which
        counted escrow twice whenever current_mortgage_payment was the payment
        on file (escrow already in it). It is now two of the payment the client
        actually makes; test_irrrl_skipped_payment_payoff checks the figures."""
        source = self._source()
        self.assertNotIn("self.current_mortgage_payment + self.monthly_escrow", source)
        self.assertIn(
            "self._irrrl_one_skipped_payment * IRRRL_SKIPPED_PAYMENTS", source
        )
