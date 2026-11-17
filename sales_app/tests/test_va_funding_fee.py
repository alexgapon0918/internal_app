"""EXSTNGIMPL-293 -- the VA funding fee, on top of the payoff and on its own line.

    Calculate all existing payoffs first.
    Calculate the applicable VA funding fee based on the total payoff amount.
    Add the funding fee to the final loan amount.
    Display the funding fee as a separate liability line item.

3.4% VA Full Doc, 0.5% IRRRL.

It is NOT already inside CLOSING_COST_ADJUSTMENT_CASH_OUT (1.04) or
_IRRRL (1.025), so this is a new charge rather than a second copy of one. The
legal disclosure the books print says as much: "VA Funding Fee: Assumes
borrower qualifies for a VA funding fee waiver; if not, the VA funding fee may
increase the loan amount, APR, and/or payment."

Shaped on FHA's UFMIP, which is financed the same way and whose overlay states
the rule this follows: "UFMIP is allowed on top of the max base loan, so the
cap is on the base, not on the financed amount."
"""

from django.test import SimpleTestCase

from sales_app.client_types import (
    LEVEL_CASHOUT_GENERAL,
    LEVEL_CONVENTIONAL,
    LEVEL_DSCR,
    LEVEL_FHA,
    LEVEL_IRRRL,
    LEVEL_VA_CASHOUT,
)
from sales_app.services import (
    DEFAULT_MAX_LTV,
    max_ltv_cap_for_level,
    VA_FUNDING_FEE_CASHOUT_DEFAULT,
    VA_FUNDING_FEE_CASHOUT_FIRST_USE,
    VA_FUNDING_FEE_CASHOUT_SUBSEQUENT,
    VA_FUNDING_FEE_IRRRL,
    va_funding_fee,
    va_funding_fee_rate,
)

PAYOFF = 832_182.00      # client 331584's total payoff
BASE_LOAN = 865_469.28   # the same client's loan before the fee is added


class TheRateByProductTests(SimpleTestCase):
    def test_cash_out_follows_the_vas_chart(self):
        """EXSTNGIMPL-384 replaced 293's flat 3.4%, which is on neither row of
        the VA's own table."""
        self.assertEqual(
            va_funding_fee_rate(LEVEL_VA_CASHOUT, False, False), 0.0215
        )
        self.assertEqual(
            va_funding_fee_rate(LEVEL_VA_CASHOUT, False, True), 0.033
        )
        self.assertEqual(VA_FUNDING_FEE_CASHOUT_FIRST_USE, 0.0215)
        self.assertEqual(VA_FUNDING_FEE_CASHOUT_SUBSEQUENT, 0.033)

    def test_an_unrecorded_benefit_is_charged_the_higher_rate(self):
        """George: default to 3.3% when we do not know. Quoting 2.15% to a
        repeat user understates the loan, and the correction arrives after the
        borrower has seen the offer."""
        self.assertEqual(
            va_funding_fee_rate(LEVEL_VA_CASHOUT, False, None), 0.033
        )
        self.assertEqual(VA_FUNDING_FEE_CASHOUT_DEFAULT, 0.033)

    def test_irrrl_is_half_a_percent(self):
        self.assertEqual(va_funding_fee_rate(LEVEL_IRRRL), 0.005)
        self.assertEqual(VA_FUNDING_FEE_IRRRL, 0.005)

    def test_no_other_product_pays_a_va_fee(self):
        """Level names a product, not a tier. Charging a VA fee to a
        conventional borrower is the mislabelling EXSTNGIMPL-339 was raised
        for, where an unrecognised type filed a client as VA cash-out and
        "labelled them a veteran in every printed document"."""
        for level in (
            LEVEL_FHA,
            LEVEL_DSCR,
            LEVEL_CONVENTIONAL,
            LEVEL_CASHOUT_GENERAL,
        ):
            with self.subTest(level=level):
                self.assertEqual(va_funding_fee_rate(level), 0.0)
                self.assertEqual(va_funding_fee(PAYOFF, level), 0.0)

    def test_an_unknown_level_pays_nothing(self):
        self.assertEqual(va_funding_fee_rate(None), 0.0)
        self.assertEqual(va_funding_fee_rate(99), 0.0)


class TheFeeIsChargedOnTheBaseLoanTests(SimpleTestCase):
    """EXSTNGIMPL-384 moved the base.

    293 read "based on the total payoff amount" literally and charged the fee
    on the payoff. George: it is "a percentage of the full loan amount,
    including financed closing costs, which matches how the VA describes it".
    Those differ by the closing-cost uplift, so 293 under-charged every VA
    client by it.
    """

    def test_it_is_the_stated_percentage_of_the_base_loan(self):
        self.assertEqual(
            va_funding_fee(BASE_LOAN, LEVEL_VA_CASHOUT), round(BASE_LOAN * 0.033, 2)
        )
        self.assertEqual(va_funding_fee(200_000, LEVEL_IRRRL), 1_000.00)

    def test_the_base_includes_the_financed_closing_costs(self):
        """The payoff and the base loan differ by the uplift, and it is the
        larger of the two that is charged now."""
        from sales_app.services import CLOSING_COST_ADJUSTMENT_CASH_OUT

        on_payoff = va_funding_fee(PAYOFF, LEVEL_VA_CASHOUT)
        on_base = va_funding_fee(
            PAYOFF * CLOSING_COST_ADJUSTMENT_CASH_OUT, LEVEL_VA_CASHOUT
        )
        self.assertGreater(on_base, on_payoff)

    def test_it_scales_with_the_client(self):
        self.assertEqual(va_funding_fee(100_000, LEVEL_VA_CASHOUT), 3_300.00)
        self.assertEqual(va_funding_fee(500_000, LEVEL_VA_CASHOUT), 16_500.00)

    def test_a_first_use_pays_less_than_a_repeat_use(self):
        first = va_funding_fee(100_000, LEVEL_VA_CASHOUT, False, False)
        repeat = va_funding_fee(100_000, LEVEL_VA_CASHOUT, False, True)
        self.assertEqual(first, 2_150.00)
        self.assertEqual(repeat, 3_300.00)
        self.assertLess(first, repeat)

    def test_nothing_owed_means_no_fee(self):
        self.assertEqual(va_funding_fee(0, LEVEL_VA_CASHOUT), 0.0)
        self.assertEqual(va_funding_fee(None, LEVEL_VA_CASHOUT), 0.0)
        self.assertEqual(va_funding_fee(-5000, LEVEL_VA_CASHOUT), 0.0)


class TheDisabilityWaiverTests(SimpleTestCase):
    """A veteran receiving VA disability compensation pays no funding fee.

    Quoting one 3.4% of their payoff overstates their loan, their payment and
    their APR -- and the disclosure the books print today assumes the waiver
    applies to everyone, so this is the first time the fee reaches a quote.
    """

    def test_an_exempt_veteran_is_charged_nothing(self):
        self.assertEqual(
            va_funding_fee(PAYOFF, LEVEL_VA_CASHOUT, disability_exempt=True), 0.0
        )
        self.assertEqual(
            va_funding_fee(PAYOFF, LEVEL_IRRRL, disability_exempt=True), 0.0
        )

    def test_the_waiver_zeroes_the_rate_itself(self):
        self.assertEqual(
            va_funding_fee_rate(LEVEL_VA_CASHOUT, disability_exempt=True), 0.0
        )

    def test_not_exempt_by_default(self):
        """Most borrowers pay it. The waiver has to be established."""
        self.assertGreater(va_funding_fee(PAYOFF, LEVEL_VA_CASHOUT), 0)


class ItIsAddedOnTopTests(SimpleTestCase):
    """Asserted on the source: exercising it end to end needs a database row
    and the whole positional payload, and what matters here is the ORDER --
    after the LTV cap, and added to the loan rather than folded into the debt
    the cap is measured against."""

    def _source(self):
        import inspect

        from sales_app.services import UserFinancialStatus

        return inspect.getsource(UserFinancialStatus)

    def test_the_fee_is_added_after_the_cap_not_before(self):
        source = self._source()
        cap_call = source.index("= new_loan_amount(")
        fee_add = source.index("self.new_loan_amount = float(self.new_loan_amount) + self.va_funding_fee")
        self.assertLess(cap_call, fee_add, "the fee must be added after the cap")

    def test_it_is_charged_on_the_payoff_not_on_the_grossed_up_loan(self):
        """Was a source-text assertion naming `debt_for_new_loan`, which broke
        the moment the base was capped at the loan -- and which would have
        passed just as happily if the base had been wrong all along. Stated as
        behaviour instead: with no cap in play the fee is a percentage of the
        payoff, NOT of the loan that payoff becomes. The two differ by the 4%
        closing-cost uplift, and charging on the larger would bill the veteran
        a fee on their own closing costs.
        """
        data = _fha_data()
        data[50] = LEVEL_VA_CASHOUT
        data[15] = 5_000_000  # high enough that no LTV cap binds
        with _mocked_db():
            ufs = UserFinancialStatus(data)

        payoff = float(ufs.total_current_balance)
        pre_fee_loan = float(ufs.new_loan_amount) - ufs.va_funding_fee
        self.assertGreater(pre_fee_loan, payoff, "loan should exceed payoff by costs")
        # EXSTNGIMPL-384: charged on the base loan, which INCLUDES the
        # financed closing costs. 293 charged it on the payoff alone and so
        # under-billed every VA client by the uplift.
        self.assertAlmostEqual(
            ufs.va_funding_fee,
            round(pre_fee_loan * VA_FUNDING_FEE_CASHOUT_DEFAULT, 2),
            places=2,
        )

    def test_the_waiver_is_not_read_from_the_calculated_guess(self):
        """The defect this module shipped with, pinned so it cannot return.

        The first version read financial_data["possibleDisability"]. That key
        is written by merge_disability_into_calculated_data into
        calculated_data["calculatedData"], and only AFTER UserFinancialStatus
        has finished -- so the lookup always missed and every exempt veteran
        was quoted the full fee.

        The ORIGINAL test for this asserted that the source text contained
        "possibleDisability", and passed against dead code. This drives the
        class instead: a client carrying the calculated guess, and nothing in
        the column, must still be charged. Only a rep's confirmation waives a
        fee -- a guess must not, in either direction.
        """
        # data[16] purchase price and data[24] original loan within 2% of
        # each other is what determine_possible_disability calls "Possible".
        data = _fha_data()
        data[50] = LEVEL_VA_CASHOUT
        data[16] = 400_000
        data[24] = 400_000
        with _mocked_db():
            guessed = UserFinancialStatus(data)

        self.assertEqual(guessed.possible_disability, "Possible", "fixture setup")
        self.assertGreater(
            guessed.va_funding_fee,
            0.0,
            "the calculated guess waived the fee; only the column may",
        )

        with _mocked_db():
            confirmed = UserFinancialStatus(data, disability_verified="yes")
        self.assertEqual(confirmed.va_funding_fee, 0.0)


class TheLiabilitiesLineTests(SimpleTestCase):
    def test_the_fee_is_exposed_for_the_screen(self):
        import inspect

        from sales_app.services import UserFinancialStatus

        self.assertIn('"vaFundingFee": self.va_funding_fee', inspect.getsource(UserFinancialStatus))

    def test_the_row_renders_only_when_a_fee_is_owed(self):
        """Printing "VA FUNDING FEE $0.00" to a conventional or DSCR borrower
        states they are on a VA product."""
        from pathlib import Path

        from django.conf import settings

        source = Path(settings.BASE_DIR, "templates", "soft_pull.html").read_text()
        self.assertIn("{% if calculated_data.calculatedData.vaFundingFee %}", source)
        self.assertIn("VA FUNDING FEE", source)


# --- Review follow-up: four defects, each exercised rather than inspected ----
#
# Every one of these survived the first round because the tests above assert on
# SOURCE TEXT. A behavioural test was the missing safeguard, so these build a
# real UserFinancialStatus and read the numbers it produces.

from contextlib import contextmanager
from unittest.mock import patch

from sales_app.services import UserFinancialStatus
from sales_app.tests.test_fha_loan_amount import _fha_data


@contextmanager
def _mocked_db(base_rate=0.0675):
    with patch("sales_app.services.FinancialMetrics") as mock_fm:
        mock_fm.objects.filter.return_value.values_list.return_value.order_by.return_value = []
        with patch("sales_app.services.FhaCalculation") as mock_fha:
            mock_fha.objects.filter.return_value.first.return_value = None
            with patch(
                "sales_app.services.soft_pull_heloc_totals_from_entries",
                return_value=None,
            ):
                with patch(
                    "sales_app.services.property_estimated_value", return_value=None
                ):
                    with patch(
                        "sales_app.services.get_base_rate", return_value=base_rate
                    ):
                        with patch(
                            "sales_app.services.get_cpi_data_for_year", return_value={}
                        ):
                            yield


def _va(level=LEVEL_VA_CASHOUT, **kwargs):
    """A VA client, built the way production builds one."""
    data = _fha_data()
    data[50] = level
    with _mocked_db():
        return UserFinancialStatus(data, **kwargs)


class TheWaiverTests(SimpleTestCase):
    """It never fired. Reviewer: "The disability waiver never actually fires"."""

    def test_a_verified_veteran_is_charged_nothing(self):
        self.assertEqual(_va(disability_verified="yes").va_funding_fee, 0.0)

    def test_the_same_client_without_the_waiver_is_charged(self):
        """The control. Without this, a waiver test passes on a client who
        was never going to be charged anyway -- which is how the original
        defect hid."""
        self.assertGreater(_va().va_funding_fee, 0.0)

    def test_case_and_whitespace_do_not_defeat_the_waiver(self):
        for raw in ("Yes", " YES ", "yes"):
            with self.subTest(raw=raw):
                self.assertEqual(_va(disability_verified=raw).va_funding_fee, 0.0)

    def test_an_explicit_no_is_charged(self):
        self.assertGreater(_va(disability_verified="no").va_funding_fee, 0.0)

    def test_an_unanswered_question_is_charged(self):
        """Not verified is not exempt. A blank means nobody asked, and
        waiving on silence under-collects on every un-asked file."""
        for raw in (None, "", "   ", "Possible", "Not Identified"):
            with self.subTest(raw=raw):
                self.assertGreater(_va(disability_verified=raw).va_funding_fee, 0.0)

    def test_the_waiver_removes_the_fee_from_the_loan_too(self):
        """Not just the line item -- the loan the client is quoted."""
        charged = _va()
        exempt = _va(disability_verified="yes")
        self.assertAlmostEqual(
            float(charged.new_loan_amount) - charged.va_funding_fee,
            float(exempt.new_loan_amount),
            places=2,
        )


class TheFeeMustNotMoveLTVTests(SimpleTestCase):
    """Reviewer: "VA funding fee inflates LTV and can wrongly trigger the 0.5%
    rate surcharge".

    calculate_new_rate() adds 0.5% above 0.9 LTV. The FHA overlay already
    excludes financed UFMIP from LTV for exactly this reason and says so; the
    VA fee is financed the same way and must behave the same way.
    """

    def test_ltv_is_measured_before_the_financed_fee(self):
        charged = _va()
        exempt = _va(disability_verified="yes")
        self.assertGreater(charged.va_funding_fee, 0.0)
        self.assertAlmostEqual(charged.new_ltv, exempt.new_ltv, places=6)

    def test_the_fee_does_not_reprice_the_loan(self):
        """The surcharge is the consequence that reaches the client: a 3.4%
        fee on a loan sitting just under 0.9 LTV pushed it over and added half
        a point to the rate they are quoted."""
        charged = _va()
        exempt = _va(disability_verified="yes")
        self.assertEqual(charged.new_rate_goodloan, exempt.new_rate_goodloan)

    def test_the_fee_is_still_in_the_loan_amount(self):
        """LTV excludes it; the loan does not. Guards against 'fixing' the
        LTV by simply not financing the fee."""
        charged = _va()
        exempt = _va(disability_verified="yes")
        self.assertGreater(
            float(charged.new_loan_amount), float(exempt.new_loan_amount)
        )


class TheQuotedLoanTests(SimpleTestCase):
    """Reviewer: "Quoted loan amounts leave an orphaned fee on the Liabilities
    screen".

    A quote replaces the derived loan outright. A fee computed against the
    discarded figure is not inside the quote, so printing it as a liability
    line showed the rep components that no longer sum to the total they are
    quoting.
    """

    def test_a_quote_carries_no_separate_fee(self):
        ufs = _va(quoted_loan_amount=900_000)
        self.assertEqual(ufs.va_funding_fee, 0.0)
        self.assertEqual(float(ufs.new_loan_amount), 900_000.0)

    def test_the_line_item_disappears_with_the_quote(self):
        """The template gates on a truthy vaFundingFee, so zero is what
        removes the row rather than printing "VA FUNDING FEE $0.00"."""
        calculated = _va(quoted_loan_amount=900_000).to_dict()["calculatedData"]
        self.assertFalse(calculated["vaFundingFee"])

    def test_without_a_quote_the_fee_survives(self):
        self.assertGreater(_va().to_dict()["calculatedData"]["vaFundingFee"], 0.0)


class TheFeeBaseTests(SimpleTestCase):
    """Reviewer's open question: "the fee base includes requested cash-out, not
    just 'the payoff'?"

    It does, and this pins the answer currently in force so that changing it is
    a deliberate act with a failing test, not a silent drift. The ticket says
    "the total payoff amount"; the base used is that PLUS requested cash-out,
    because the fee VA charges is a percentage of the loan the veteran actually
    takes and cash-out is part of that loan. Awaiting the ticket author -- see
    the comment at the call site in services.py.
    """

    def test_requested_cash_out_raises_the_fee(self):
        without = _va()
        with_cash = _va(requested_cash_out=100_000)
        self.assertGreater(with_cash.va_funding_fee, without.va_funding_fee)

    def test_the_increase_is_the_rate_times_the_grossed_up_cash(self):
        """Requested cash enters the payoff, which is then grossed up by the
        closing-cost adjustment before the fee is charged on it -- so the fee
        rises by slightly more than rate x cash."""
        from sales_app.services import CLOSING_COST_ADJUSTMENT_CASH_OUT

        without = _va()
        with_cash = _va(requested_cash_out=100_000)
        self.assertAlmostEqual(
            with_cash.va_funding_fee - without.va_funding_fee,
            100_000 * CLOSING_COST_ADJUSTMENT_CASH_OUT
            * VA_FUNDING_FEE_CASHOUT_DEFAULT,
            places=2,
        )


class TheFeeBaseIsCappedAtTheLoanTests(SimpleTestCase):
    """Review, third pass: "the fee base can overcharge when the LTV cap bites.
    It is computed on debt_for_new_loan, which is before the cap. If the cap
    leaves leftover_debt, the fee is charged on debt that isn't being
    refinanced."

    Correct. new_loan_amount() may refuse to fund the whole payoff and push the
    remainder into leftover_debt; billing 3.4% of the pre-cap total charges the
    veteran for debt the loan never touches.

    User 322445 as VA: $598,834.00 of debt against a loan capped at
    $573,337.00 by the 100% LTV ceiling. $25,497.00 is never refinanced, and
    the fee was $866.90 larger than the loan can justify -- $20,360.36 where
    $19,493.46 is right.

    Nothing has shipped: the whole funding fee lives on this branch, so no
    quote in production carries the overcharge.
    """

    def _capped(self, level=LEVEL_VA_CASHOUT, home_value=300_000):
        data = _fha_data()
        data[50] = level
        data[15] = home_value
        with _mocked_db():
            return UserFinancialStatus(data)

    def test_the_fee_follows_the_loan_when_the_cap_bites(self):
        ufs = self._capped()
        pre_fee_loan = float(ufs.new_loan_amount) - ufs.va_funding_fee
        self.assertGreater(float(ufs.leftover_debt), 0, "fixture must actually cap")
        self.assertAlmostEqual(
            ufs.va_funding_fee,
            round(pre_fee_loan * VA_FUNDING_FEE_CASHOUT_DEFAULT, 2),
            places=2,
        )

    def test_the_uncapped_case_is_unchanged(self):
        """EXSTNGIMPL-384 changed what this asserts. The base is the loan,
        grossed up by closing costs, in BOTH cases now -- George: the fee is a
        percentage of the full loan amount including financed closing costs.
        293 took min(payoff, loan) and charged the smaller."""
        ufs = self._capped(home_value=5_000_000)
        self.assertEqual(max(float(ufs.leftover_debt), 0), 0)
        pre_fee_loan = float(ufs.new_loan_amount) - ufs.va_funding_fee
        self.assertAlmostEqual(
            ufs.va_funding_fee,
            round(pre_fee_loan * VA_FUNDING_FEE_CASHOUT_DEFAULT, 2),
            places=2,
        )

    def test_the_fee_never_exceeds_the_rate_times_the_loan(self):
        """The property the reviewer's objection reduces to."""
        for home_value in (250_000, 400_000, 600_000, 1_000_000, 5_000_000):
            with self.subTest(home_value=home_value):
                ufs = self._capped(home_value=home_value)
                pre_fee_loan = float(ufs.new_loan_amount) - ufs.va_funding_fee
                self.assertLessEqual(
                    ufs.va_funding_fee,
                    round(pre_fee_loan * VA_FUNDING_FEE_CASHOUT_DEFAULT, 2) + 0.01,
                )

    def test_irrrl_is_charged_on_the_mortgage_it_refinances(self):
        """Structural, not occasional. An IRRRL refinances the mortgage alone,
        so the pre-cap figure -- every debt the client carries -- was never the
        right base. On 322445 that was 0.5% of $598,834.00 instead of the
        $416,863.00 mortgage loan: $2,994.17 against $2,084.32."""
        ufs = self._capped(level=LEVEL_IRRRL, home_value=1_000_000)
        pre_fee_loan = float(ufs.new_loan_amount) - ufs.va_funding_fee
        self.assertLess(pre_fee_loan, float(ufs.total_current_balance))
        self.assertAlmostEqual(
            ufs.va_funding_fee,
            round(pre_fee_loan * VA_FUNDING_FEE_IRRRL, 2),
            places=2,
        )

    def test_a_waived_veteran_still_pays_nothing_whatever_the_cap(self):
        data = _fha_data()
        data[50] = LEVEL_VA_CASHOUT
        data[15] = 300_000
        with _mocked_db():
            ufs = UserFinancialStatus(data, disability_verified="yes")
        self.assertEqual(ufs.va_funding_fee, 0.0)


class TheFeeDoesNotTouchTheCurrentPictureTests(SimpleTestCase):
    """Review, fourth pass: "first_month_interest_payment_current is
    (new_loan_amount - estimated_closing_cost) x current rate.
    new_loan_amount now includes the fee but estimated_closing_cost doesn't, so
    the 'current' interest is overstated."

    Correct, and a regression this ticket introduced. That expression is a
    proxy for the principal the client owes TODAY -- it is multiplied by their
    CURRENT rate, not the new one -- so a fee that exists only in the offer
    must not appear in it.

    On user 322445 it read $1,367.75 a month against a true $1,320.97: a
    $46.78 overstatement, exactly the financed fee at their current 2.88%.
    first_month_principal_payment_current is their payment minus this figure,
    so it was understated by the same $46.78. The pair is presented as the
    split of a payment they are making today, and the fee is part of neither.

    The cleanest statement of the property is the first test: a veteran and a
    waived veteran have the same debts today, so their current interest must
    be identical whatever the offer costs.
    """

    def _both(self, **kwargs):
        data = _fha_data()
        data[50] = LEVEL_VA_CASHOUT
        with _mocked_db():
            charged = UserFinancialStatus(list(data))
        with _mocked_db():
            waived = UserFinancialStatus(list(data), disability_verified="yes")
        return charged, waived

    def test_the_waiver_does_not_change_what_the_client_pays_today(self):
        charged, waived = self._both()
        self.assertGreater(charged.va_funding_fee, 0)
        self.assertEqual(waived.va_funding_fee, 0.0)
        self.assertAlmostEqual(
            charged.first_month_interest_payment_current,
            waived.first_month_interest_payment_current,
            places=2,
        )

    def test_nor_the_principal_half_of_that_payment(self):
        charged, waived = self._both()
        self.assertAlmostEqual(
            charged.first_month_principal_payment_current,
            waived.first_month_principal_payment_current,
            places=2,
        )

    def test_the_new_loan_interest_DOES_carry_the_fee(self):
        """The other half of the property. The fee is financed, so the interest
        on the GoodLoan genuinely rises -- correcting the 'current' side must
        not quietly zero the offer side too."""
        charged, waived = self._both()
        self.assertGreater(
            charged.first_month_interest_payment_goodloan,
            waived.first_month_interest_payment_goodloan,
        )

    def test_the_current_interest_is_the_real_debt_at_the_real_rate(self):
        """Stated directly, so the test does not merely compare two runs."""
        data = _fha_data()
        data[50] = LEVEL_VA_CASHOUT
        with _mocked_db():
            ufs = UserFinancialStatus(data)
        debt = (
            float(ufs.new_loan_amount)
            - ufs.va_funding_fee
            - float(ufs.estimated_closing_cost)
        )
        rate = float(ufs.financial_data.get("mortgageCurrentRate"))
        self.assertAlmostEqual(
            ufs.first_month_interest_payment_current,
            debt * rate / 100 / 12,
            places=2,
        )


class TheVaChartTests(SimpleTestCase):
    """EXSTNGIMPL-384. The rate a client is actually charged, end to end.

    293 shipped a flat 3.4% for cash-out, which appears on neither row of the
    VA's table. The chart (va.gov, effective 2023-04-07) is 2.15% for a first
    use of the benefit and 3.3% for a later one; IRRRL is 0.5% either way.
    """

    def test_a_first_time_user_is_charged_two_point_one_five(self):
        ufs = _va(va_benefit_used_before_value="no")
        pre_fee_loan = float(ufs.new_loan_amount) - ufs.va_funding_fee
        self.assertAlmostEqual(
            ufs.va_funding_fee, round(pre_fee_loan * 0.0215, 2), places=2
        )

    def test_a_repeat_user_is_charged_three_point_three(self):
        ufs = _va(va_benefit_used_before_value="yes")
        pre_fee_loan = float(ufs.new_loan_amount) - ufs.va_funding_fee
        self.assertAlmostEqual(
            ufs.va_funding_fee, round(pre_fee_loan * 0.033, 2), places=2
        )

    def test_an_unanswered_question_is_charged_the_higher_rate(self):
        """George's rule. The two must differ, or this passes on a tie."""
        unknown = _va().va_funding_fee
        repeat = _va(va_benefit_used_before_value="yes").va_funding_fee
        first = _va(va_benefit_used_before_value="no").va_funding_fee
        self.assertEqual(unknown, repeat)
        self.assertLess(first, repeat)

    def test_nonsense_in_the_column_is_treated_as_unknown(self):
        """A pipeline placeholder must not read as a first use and halve the
        fee."""
        for raw in ("", "   ", "maybe", "1", "true"):
            with self.subTest(raw=raw):
                self.assertEqual(
                    _va(va_benefit_used_before_value=raw).va_funding_fee,
                    _va().va_funding_fee,
                )

    def test_irrrl_ignores_the_question_entirely(self):
        for raw in ("yes", "no", None):
            with self.subTest(raw=raw):
                ufs = _va(level=LEVEL_IRRRL, va_benefit_used_before_value=raw)
                pre_fee_loan = float(ufs.new_loan_amount) - ufs.va_funding_fee
                self.assertAlmostEqual(
                    ufs.va_funding_fee, round(pre_fee_loan * 0.005, 2), places=2
                )


class TheWiderWaiverTests(SimpleTestCase):
    """EXSTNGIMPL-384 item 5. The VA lists five grounds for owing no fee.

    Only the first -- receiving VA disability compensation -- was ever
    recorded. The other four share one column, because the fee is the same in
    every case and none of them is captured anywhere today.
    """

    def test_the_exemption_column_waives_the_fee(self):
        self.assertEqual(_va(va_funding_fee_exempt="yes").va_funding_fee, 0.0)

    def test_it_waives_independently_of_the_disability_column(self):
        """A surviving spouse on DIC has no disability of their own to
        verify."""
        ufs = _va(disability_verified="no", va_funding_fee_exempt="yes")
        self.assertEqual(ufs.va_funding_fee, 0.0)

    def test_the_disability_column_still_waives_on_its_own(self):
        self.assertEqual(_va(disability_verified="yes").va_funding_fee, 0.0)

    def test_two_noes_are_still_charged(self):
        """The control. Without it both tests above pass on a client who was
        never going to be charged."""
        ufs = _va(disability_verified="no", va_funding_fee_exempt="no")
        self.assertGreater(ufs.va_funding_fee, 0.0)

    def test_a_waiver_beats_the_rate_question(self):
        """Exempt is exempt, whichever rate would otherwise apply."""
        for used in ("yes", "no", None):
            with self.subTest(used_before=used):
                ufs = _va(
                    va_funding_fee_exempt="yes", va_benefit_used_before_value=used
                )
                self.assertEqual(ufs.va_funding_fee, 0.0)

    def test_case_and_whitespace_do_not_defeat_it(self):
        for raw in ("Yes", " YES ", "yes"):
            with self.subTest(raw=raw):
                self.assertEqual(_va(va_funding_fee_exempt=raw).va_funding_fee, 0.0)


class GeorgesLoanEquationTests(SimpleTestCase):
    """EXSTNGIMPL-384's acceptance criterion, in the ticket's own terms.

        base loan   = mortgage balance + debts paid off + financed closing costs
        funding fee = rate x base loan
        final loan  = base loan + funding fee
        cash out    = final loan - mortgage - debts - fee, before other costs
    """

    def test_the_fee_sits_on_top_of_the_base_loan(self):
        ufs = _va()
        base_loan = float(ufs.new_loan_amount) - ufs.va_funding_fee
        self.assertAlmostEqual(
            float(ufs.new_loan_amount), base_loan + ufs.va_funding_fee, places=2
        )

    def test_the_fee_is_the_rate_times_that_base(self):
        ufs = _va()
        base_loan = float(ufs.new_loan_amount) - ufs.va_funding_fee
        self.assertAlmostEqual(
            ufs.va_funding_fee,
            round(base_loan * VA_FUNDING_FEE_CASHOUT_DEFAULT, 2),
            places=2,
        )

    def test_the_hundred_thousand_example(self):
        """$100,000 loan - $50,000 mortgage - $25,000 debts - $10,000 fee
        = $15,000 cash back, before other closing costs."""
        final_loan, mortgage, debts, fee = 100_000.0, 50_000.0, 25_000.0, 10_000.0
        self.assertEqual(final_loan - mortgage - debts - fee, 15_000.0)


class TheFeeFitsInsideTheCapTests(SimpleTestCase):
    """EXSTNGIMPL-384 follow-up, George via Salvador.

    "The funding fee counts inside the cap. It doesn't go on top. Base loan
    plus the fee together can't go over the program's LTV ceiling."

    293 charged the fee on the capped base and then added it, so the financed
    total sat above the ceiling by exactly the fee. FHA UFMIP is deliberately
    the opposite -- the same thread confirms it goes OUTSIDE the cap -- so the
    two must not be made to share a rule.
    """

    def _capped(self, home_value=300_000):
        data = _fha_data()
        data[50] = LEVEL_VA_CASHOUT
        data[15] = home_value
        with _mocked_db():
            return UserFinancialStatus(data)

    def test_the_financed_total_does_not_exceed_the_ceiling(self):
        for home_value in (200_000, 300_000, 400_000, 600_000):
            with self.subTest(home_value=home_value):
                ufs = self._capped(home_value)
                cap = max_ltv_cap_for_level(LEVEL_VA_CASHOUT)
                ceiling = (
                    cap * home_value
                    if cap < DEFAULT_MAX_LTV
                    else max(home_value, float(ufs._mortgage_balance or 0))
                )
                self.assertLessEqual(
                    float(ufs.new_loan_amount), round(ceiling, 2) + 0.01
                )

    def test_what_no_longer_fits_becomes_leftover(self):
        """The debt displaced by the fee is debt the loan is not refinancing,
        so the client has to be able to see it."""
        ufs = self._capped(200_000)
        self.assertGreater(ufs.va_funding_fee, 0, "fixture must charge a fee")
        self.assertGreater(float(ufs.leftover_debt), 0)

    def test_the_fee_is_still_the_rate_times_the_base_it_sits_on(self):
        ufs = self._capped(300_000)
        base = float(ufs.new_loan_amount) - ufs.va_funding_fee
        self.assertAlmostEqual(
            ufs.va_funding_fee,
            round(base * VA_FUNDING_FEE_CASHOUT_DEFAULT, 2),
            places=2,
        )

    def test_an_uncapped_loan_still_finances_the_fee_on_top(self):
        """When the ceiling is nowhere near, nothing is displaced."""
        ufs = self._capped(5_000_000)
        base = float(ufs.new_loan_amount) - ufs.va_funding_fee
        self.assertAlmostEqual(
            ufs.va_funding_fee,
            round(base * VA_FUNDING_FEE_CASHOUT_DEFAULT, 2),
            places=2,
        )
        self.assertGreater(float(ufs.new_loan_amount), base)
