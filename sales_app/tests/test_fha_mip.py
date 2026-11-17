"""FHA upfront and annual mortgage insurance (EXSTNGIMPL-293, jane's chart).

jane on the ticket: "FHA pays a 1.75% FHA UFMIP and monthly MI. MI is based on
the loan terms. There is a chart for that" -- then supplied it, from HUD
Mortgagee Letter 2023-05, effective 20 March 2023 and still in force in 2026.

Every row of both tables is asserted below. The chart is the requirement, so
the tests are the chart: if a rate here is wrong, a borrower is quoted the
wrong monthly payment, and no amount of downstream testing catches it.

"Limit" is the national conforming loan limit -- ML 2023-05 ties the base-loan
threshold to it. The letter's table prints $726,200, the 2023 limit; in 2026
it is $832,750.

    Term longer than 15 years
      <= limit   LTV <= 95%    0.50%   11 yrs if LTV <= 90%, else life
      <= limit   LTV >  95%    0.55%   life of loan
      >  limit   LTV <= 95%    0.70%   11 yrs if LTV <= 90%, else life
      >  limit   LTV >  95%    0.75%   life of loan

    Term 15 years or less
      <= limit   LTV <= 90%    0.15%   11 years
      <= limit   LTV >  90%    0.40%   life of loan
      >  limit   LTV <= 78%    0.15%   11 years
      >  limit   LTV 78-90%    0.40%   11 years
      >  limit   LTV >  90%    0.65%   life of loan
"""

from contextlib import contextmanager
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from sales_app.loan_limits import conforming_loan_limit
from sales_app.services import (
    FHA_UFMIP_RATE,
    MIP_ELEVEN_YEARS,
    MIP_LIFE_OF_LOAN,
    fha_annual_mip_rate,
    fha_mip_loan_threshold,
    fha_monthly_mip,
    fha_upfront_mip,
)

SMALL = 300_000.0  # under the conforming threshold
LARGE = 900_000.0  # over it
LONG = 360  # 30 years
SHORT = 180  # 15 years exactly -- "15 years or less"
IN_2025 = date(2025, 6, 1)  # conforming limit $806,500
IN_2026 = date(2026, 1, 15)  # conforming limit $832,750


class TheLongTermTableTests(SimpleTestCase):
    def test_small_loan_at_or_below_95(self):
        self.assertEqual(fha_annual_mip_rate(SMALL, 0.95, LONG)[0], 0.0050)

    def test_small_loan_above_95(self):
        rate, duration = fha_annual_mip_rate(SMALL, 0.96, LONG)
        self.assertEqual(rate, 0.0055)
        self.assertEqual(duration, MIP_LIFE_OF_LOAN)

    def test_large_loan_at_or_below_95(self):
        self.assertEqual(fha_annual_mip_rate(LARGE, 0.95, LONG)[0], 0.0070)

    def test_large_loan_above_95(self):
        rate, duration = fha_annual_mip_rate(LARGE, 0.96, LONG)
        self.assertEqual(rate, 0.0075)
        self.assertEqual(duration, MIP_LIFE_OF_LOAN)

    def test_eleven_years_at_or_below_ninety(self):
        """ "an original LTV of 90% or less means 11 years of annual MIP"."""
        for base in (SMALL, LARGE):
            with self.subTest(base=base):
                self.assertEqual(
                    fha_annual_mip_rate(base, 0.90, LONG)[1], MIP_ELEVEN_YEARS
                )

    def test_life_of_loan_just_above_ninety(self):
        for base in (SMALL, LARGE):
            with self.subTest(base=base):
                self.assertEqual(
                    fha_annual_mip_rate(base, 0.9001, LONG)[1], MIP_LIFE_OF_LOAN
                )


class TheShortTermTableTests(SimpleTestCase):
    """A different shape from the long-term table -- two bands for small loans,
    three for large -- which is why they are not folded together."""

    def test_small_loan_at_or_below_ninety(self):
        self.assertEqual(
            fha_annual_mip_rate(SMALL, 0.90, SHORT), (0.0015, MIP_ELEVEN_YEARS)
        )

    def test_small_loan_above_ninety(self):
        self.assertEqual(
            fha_annual_mip_rate(SMALL, 0.91, SHORT), (0.0040, MIP_LIFE_OF_LOAN)
        )

    def test_large_loan_at_or_below_seventy_eight(self):
        self.assertEqual(
            fha_annual_mip_rate(LARGE, 0.78, SHORT), (0.0015, MIP_ELEVEN_YEARS)
        )

    def test_large_loan_between_seventy_eight_and_ninety(self):
        self.assertEqual(
            fha_annual_mip_rate(LARGE, 0.85, SHORT), (0.0040, MIP_ELEVEN_YEARS)
        )

    def test_large_loan_above_ninety(self):
        self.assertEqual(
            fha_annual_mip_rate(LARGE, 0.91, SHORT), (0.0065, MIP_LIFE_OF_LOAN)
        )

    def test_fifteen_years_exactly_uses_the_short_table(self):
        """ "15 years or less" -- 180 months is inside it, 181 is not."""
        self.assertEqual(fha_annual_mip_rate(SMALL, 0.85, 180)[0], 0.0015)
        self.assertEqual(fha_annual_mip_rate(SMALL, 0.85, 181)[0], 0.0050)


class TheThresholdTests(SimpleTestCase):
    def test_the_boundary_is_inclusive_of_the_smaller_tier(self):
        """ "Less than or equal to" the limit -- the limit itself is small."""
        limit = fha_mip_loan_threshold()
        self.assertEqual(fha_annual_mip_rate(limit, 0.95, LONG)[0], 0.0050)
        self.assertEqual(fha_annual_mip_rate(limit + 1, 0.95, LONG)[0], 0.0070)

    def test_it_is_the_national_conforming_limit(self):
        """ML 2023-05 "amends the Base Loan amount threshold used to establish
        MIP rates to the national conforming loan limit" -- the same dated
        table the high-balance adjustment reads, not a figure of its own."""
        self.assertEqual(fha_mip_loan_threshold(), float(conforming_loan_limit()))
        self.assertEqual(fha_mip_loan_threshold(IN_2026), 832_750.0)

    def test_it_moves_with_the_year(self):
        """$810,000 was over the 2025 limit ($806,500) and is under 2026's."""
        self.assertEqual(fha_mip_loan_threshold(IN_2025), 806_500.0)
        self.assertEqual(fha_annual_mip_rate(810_000, 0.85, LONG, IN_2025)[0], 0.0070)
        self.assertEqual(fha_annual_mip_rate(810_000, 0.85, LONG, IN_2026)[0], 0.0050)


class TheConformingLimitBandTests(SimpleTestCase):
    """The band the hardcoded $726,200 got wrong: in 2026 a base loan up to
    $832,750 is on the small-loan table. Every LTV tier of both term tables
    at $726,200 (the old line), $800,000 (inside the band), $832,750 (the 2026
    limit) and $832,751 (the first dollar over it), against ML 2023-05."""

    SMALL_TABLE = {
        # (term, LTV): (rate, duration) -- base <= the conforming limit
        (LONG, 0.85): (0.0050, MIP_ELEVEN_YEARS),  # <= 90%
        (LONG, 0.90): (0.0050, MIP_ELEVEN_YEARS),
        (LONG, 0.93): (0.0050, MIP_LIFE_OF_LOAN),  # > 90% but <= 95%
        (LONG, 0.95): (0.0050, MIP_LIFE_OF_LOAN),
        (LONG, 0.965): (0.0055, MIP_LIFE_OF_LOAN),  # > 95%
        (SHORT, 0.75): (0.0015, MIP_ELEVEN_YEARS),  # <= 90%
        (SHORT, 0.85): (0.0015, MIP_ELEVEN_YEARS),
        (SHORT, 0.90): (0.0015, MIP_ELEVEN_YEARS),
        (SHORT, 0.93): (0.0040, MIP_LIFE_OF_LOAN),  # > 90%
    }
    LARGE_TABLE = {
        # base > the conforming limit
        (LONG, 0.85): (0.0070, MIP_ELEVEN_YEARS),
        (LONG, 0.90): (0.0070, MIP_ELEVEN_YEARS),
        (LONG, 0.93): (0.0070, MIP_LIFE_OF_LOAN),
        (LONG, 0.95): (0.0070, MIP_LIFE_OF_LOAN),
        (LONG, 0.965): (0.0075, MIP_LIFE_OF_LOAN),
        (SHORT, 0.75): (0.0015, MIP_ELEVEN_YEARS),  # <= 78%
        (SHORT, 0.78): (0.0015, MIP_ELEVEN_YEARS),
        (SHORT, 0.85): (0.0040, MIP_ELEVEN_YEARS),  # > 78% but <= 90%
        (SHORT, 0.90): (0.0040, MIP_ELEVEN_YEARS),
        (SHORT, 0.93): (0.0065, MIP_LIFE_OF_LOAN),  # > 90%
    }

    def _check(self, base, table):
        for (term, ltv), expected in table.items():
            with self.subTest(base=base, term=term, ltv=ltv):
                self.assertEqual(
                    fha_annual_mip_rate(base, ltv, term, IN_2026), expected
                )

    def test_726200_is_on_the_small_table(self):
        self._check(726_200, self.SMALL_TABLE)

    def test_800000_is_on_the_small_table(self):
        """Charged 70 bps, not 50, while the threshold was hardcoded."""
        self._check(800_000, self.SMALL_TABLE)

    def test_832750_the_2026_limit_is_on_the_small_table(self):
        self._check(832_750, self.SMALL_TABLE)

    def test_832751_is_on_the_large_table(self):
        self._check(832_751, self.LARGE_TABLE)

    def test_the_monthly_premium_in_the_band(self):
        """$800,000 at 85% LTV over 30 years: $333.33 a month, not $466.67."""
        rate, _ = fha_annual_mip_rate(800_000, 0.85, LONG, IN_2026)
        self.assertAlmostEqual(fha_monthly_mip(800_000, rate), 333.33, places=2)


class TheUpfrontPremiumTests(SimpleTestCase):
    def test_it_is_a_flat_one_point_seven_five_percent(self):
        """ "regardless of credit, LTV or term"."""
        self.assertEqual(fha_upfront_mip(300_000), 5_250.00)
        self.assertEqual(FHA_UFMIP_RATE, 0.0175)

    def test_it_does_not_vary_with_anything_else(self):
        self.assertEqual(fha_upfront_mip(300_000), round(300_000 * 0.0175, 2))

    def test_no_loan_means_no_premium(self):
        for empty in (0, None, "", -5):
            with self.subTest(empty=empty):
                self.assertEqual(fha_upfront_mip(empty), 0.0)


class TheMonthlyPremiumTests(SimpleTestCase):
    def test_jane_worked_example(self):
        """ "$300,000 x 0.55% / 12 is about $137.50 a month"."""
        self.assertAlmostEqual(fha_monthly_mip(300_000, 0.0055), 137.50, places=2)

    def test_it_is_zero_without_a_rate(self):
        self.assertEqual(fha_monthly_mip(300_000, None), 0.0)
        self.assertEqual(fha_monthly_mip(300_000, 0), 0.0)


class ItRefusesToGuessTests(SimpleTestCase):
    """A wrong MIP is a wrong monthly payment on a quote, so missing inputs
    produce no answer rather than a default."""

    def test_missing_inputs_give_no_tier(self):
        for args in (
            (0, 0.9, LONG),
            (SMALL, 0, LONG),
            (SMALL, 0.9, 0),
            (None, None, None),
            ("x", "y", "z"),
        ):
            with self.subTest(args=args):
                self.assertEqual(fha_annual_mip_rate(*args), (None, None))


class TheCashOutCaseTests(SimpleTestCase):
    """jane: "FHA cash-out is capped at 80% LTV, so on a term over 15 years it
    will always land in the 0.50% tier (or 0.70% for loans above $726,200)".
    Her $726,200 is the 2023 conforming limit; the line is the current one."""

    def test_a_capped_cash_out_lands_in_the_lowest_long_term_tier(self):
        self.assertEqual(
            fha_annual_mip_rate(SMALL, 0.80, LONG), (0.0050, MIP_ELEVEN_YEARS)
        )
        self.assertEqual(
            fha_annual_mip_rate(LARGE, 0.80, LONG), (0.0070, MIP_ELEVEN_YEARS)
        )


class TheLiabilitiesRowsTests(SimpleTestCase):
    """jane on the ticket: the UFMIP "is usually financed into the loan, like
    the VA funding fee, so it can be shown the same way: as its own line, added
    to the loan amount"."""

    def _source(self):
        from pathlib import Path

        from django.conf import settings

        return Path(settings.BASE_DIR, "templates", "soft_pull.html").read_text()

    def test_the_upfront_premium_has_its_own_row(self):
        source = self._source()
        self.assertIn("FHA UPFRONT MIP", source)
        self.assertIn("calculated_data.calculatedData.fhaUfmip", source)

    def test_monthly_mi_has_its_own_row(self):
        source = self._source()
        self.assertIn("FHA MONTHLY MI", source)
        self.assertIn("calculated_data.calculatedData.fhaMonthlyMip", source)

    def test_the_upfront_premium_sits_in_the_balance_column(self):
        """It is borrowed, so it belongs with the other amounts that build the
        loan -- beside the VA funding fee."""
        source = self._source()
        # The RENDERED label, not the first mention -- the comment above
        # the row quotes "FHA UPFRONT MIP $0.00" while explaining the gate.
        i = source.index('<p class="mb-0 text-uppercase">FHA UPFRONT MIP</p>')
        block = source[i : i + 500]
        self.assertIn('class="balance-column"', block)
        self.assertIn("fhaUfmip", block)

    def test_monthly_mi_sits_in_the_payment_column(self):
        """It is NOT borrowed. Putting a monthly charge in a balance column
        would add it to the loan, which is exactly wrong."""
        source = self._source()
        i = source.index('<p class="mb-0 text-uppercase">FHA MONTHLY MI</p>')
        block = source[i : i + 500]
        self.assertIn('class="payment-column"', block)
        self.assertIn("fhaMonthlyMip", block)
        self.assertIn('<div class="balance-column"></div>', block)

    def test_neither_row_shows_a_zero_to_a_non_fha_borrower(self):
        """Same rule the VA row follows: "FHA UPFRONT MIP $0.00" on a VA or
        conventional file tells that borrower they are on an FHA product."""
        source = self._source()
        self.assertIn("{% if calculated_data.calculatedData.fhaUfmip %}", source)
        self.assertIn("{% if calculated_data.calculatedData.fhaMonthlyMip %}", source)


class AQuoteClearsBothPremiumsTests(SimpleTestCase):
    """A real quote replaces the derived loan, so premiums computed against
    the discarded figure are not inside the lien -- the orphaned-fee defect
    review caught for the VA funding fee, which applies identically here.

    BOTH premiums, which an earlier version got wrong. It kept monthly MI on
    the grounds that an FHA borrower pays it every month whatever the loan was
    quoted at. True of the charge, false of the FIGURE: monthly MI is a
    percentage of a base the quote has just thrown away, so what survived was
    a monthly cost computed from a loan nobody is offering.
    """

    def _quote_branch(self):
        import inspect

        from sales_app.services import UserFinancialStatus

        source = inspect.getsource(UserFinancialStatus)
        i = source.index("if self._quoted_loan_amount is not None:")
        return source[i : i + 2600]

    def test_it_clears_the_va_funding_fee(self):
        self.assertIn("self.va_funding_fee = 0.0", self._quote_branch())

    def test_it_clears_the_upfront_premium(self):
        self.assertIn("self.fha_ufmip = 0.0", self._quote_branch())

    def test_it_clears_monthly_mi_too(self):
        """The correction. Leaving it printed a charge derived from a loan the
        quote replaced."""
        self.assertIn("self.fha_monthly_mip = 0.0", self._quote_branch())

    def test_it_clears_the_rate_and_duration_with_them(self):
        """A rate with no premium to apply it to describes nothing."""
        branch = self._quote_branch()
        self.assertIn("self.fha_annual_mip_rate = None", branch)
        self.assertIn("self.fha_mip_duration = None", branch)


class TheFrozenPathCarriesThePremiumsTests(SimpleTestCase):
    """Where the rows would otherwise never appear.

    fha_calculations is the FHA flag, and 17,126 clients carry a row -- but
    the branch that COMPUTES the premiums only runs for clients in
    FHA_DERIVE_LOAN_AMOUNT_USER_IDS, which defaults to one user. Every other
    FHA borrower takes the frozen pipeline figure, and that branch set no
    premium at all, so jane's rows were invisible to ~17,125 people.

    The rollout gate governs which loan AMOUNT we trust. It was never meant to
    decide whether a borrower is told about their mortgage insurance.
    """

    def _frozen_branch(self):
        import inspect

        from sales_app.services import UserFinancialStatus

        source = inspect.getsource(UserFinancialStatus)
        i = source.index(
            "if self.fha_details is not None and not fha_loan_amount_is_derived_for("
        )
        return source[i : source.index("elif self.fha_details is not None:", i)]

    def test_the_frozen_branch_sets_the_upfront_premium(self):
        self.assertIn("self.fha_ufmip", self._frozen_branch())

    def test_the_frozen_branch_sets_monthly_mi(self):
        self.assertIn("self.fha_monthly_mip", self._frozen_branch())

    def test_it_prefers_the_pipeline_figures(self):
        """These are the numbers the borrower was actually quoted, and the
        ones on their book and mailer."""
        branch = self._frozen_branch()
        self.assertIn("ufmip_amount", branch)
        self.assertIn("monthly_mip", branch)

    def test_the_chart_still_fills_the_gaps(self):
        """The pipeline carries no duration at all and its monthly_mip is
        NULL on some rows."""
        branch = self._frozen_branch()
        self.assertIn("fha_annual_mip_rate(", branch)
        self.assertIn("fha_monthly_mip(", branch)


class ThePipelineRateIsAPercentTests(SimpleTestCase):
    """A unit trap worth a test of its own.

    fha_calculations.annual_mip_rate is stored as a PERCENT -- 0.5 meaning
    0.5% -- while fha_annual_mip_rate() returns a decimal, 0.0050. Reading the
    pipeline value raw priced mortgage insurance at 50% of the loan. Observed
    on live rows before the fix: every FHA client reported rate 0.5.
    """

    def test_the_branch_normalises_it(self):
        branch_src = self._source()
        self.assertIn("pipeline_rate / 100.0", branch_src)

    def test_the_threshold_cannot_catch_a_real_decimal_rate(self):
        """The highest rate HUD charges is 0.0075, so nothing legitimate in
        decimal form reaches 0.02."""
        from sales_app.services import fha_annual_mip_rate

        for base, ltv, term in (
            (300_000, 0.96, 360),
            (800_000, 0.96, 360),
            (300_000, 0.80, 180),
            (800_000, 0.95, 180),
        ):
            rate, _ = fha_annual_mip_rate(base, ltv, term)
            with self.subTest(base=base, ltv=ltv, term=term):
                self.assertLess(rate, 0.02)

    def _source(self):
        import inspect

        from sales_app.services import UserFinancialStatus

        return inspect.getsource(UserFinancialStatus)


class OneBorrowerOneProductTests(SimpleTestCase):
    """A client must never be billed for two products at once.

    The pipeline's FHA flag disagrees with client_level -- 17,126 rows against
    6,339 level-3 clients, overlapping by 203 -- so most row-holders are level
    1 or 2, which the VA funding fee already charges. User 371121 would have
    printed a $17,213.52 VA funding fee AND a $9,138.37 FHA upfront premium on
    the same quote.
    """

    def test_va_levels_take_no_fha_premium(self):
        """A borrower is on one product. 371121 would otherwise print a VA
        funding fee AND an FHA upfront premium on the same quote.

        Driven through the class: this asserted on source text, which says
        nothing about whether the guard runs."""
        from sales_app.services import (
            UserFinancialStatus,
            LEVEL_IRRRL,
            LEVEL_VA_CASHOUT,
        )
        from sales_app.tests.test_va_funding_fee import _fha_data

        for level in (LEVEL_VA_CASHOUT, LEVEL_IRRRL):
            with self.subTest(level=level):
                data = _fha_data()
                data[50] = level
                with _fha_pipeline_row():
                    ufs = UserFinancialStatus(data)
                self.assertEqual(float(ufs.fha_ufmip or 0), 0.0)
                self.assertEqual(float(ufs.fha_monthly_mip or 0), 0.0)
                self.assertGreater(ufs.va_funding_fee, 0.0, "should pay the VA fee")


class BothPathsGuardAgainstVaTests(SimpleTestCase):
    """Review: "the derived-loan path has no VA guard."

    Correct, and it matters because FHA_DERIVE_LOAN_AMOUNT_USER_IDS is a list
    of user ids -- nothing stops a level 1 or 2 client being on it, and such a
    client would then be charged a VA funding fee AND an FHA premium on the
    same quote. The frozen branch already refused that; the derived one did
    not.
    """

    def _branches(self):
        import inspect

        from sales_app.services import UserFinancialStatus

        source = inspect.getsource(UserFinancialStatus)
        frozen_i = source.index(
            "if self.fha_details is not None and not fha_loan_amount_is_derived_for("
        )
        derived_i = source.index("elif self.fha_details is not None:")
        end = source.index("# A real quote beats every derived figure", derived_i)
        return source[frozen_i:derived_i], source[derived_i:end]

    def test_the_frozen_path_refuses_a_va_borrower(self):
        frozen, _ = self._branches()
        self.assertIn("on_a_va_product", frozen)

    def test_the_derived_path_refuses_one_too(self):
        _, derived = self._branches()
        self.assertIn("derived_on_a_va_product", derived)
        self.assertIn("LEVEL_VA_CASHOUT", derived)
        self.assertIn("LEVEL_IRRRL", derived)


class TheDerivedPremiumIsTheFinancedOneTests(SimpleTestCase):
    """Review: "on the derived path, the shown premium may not match what was
    added to the loan."

    It did not. That branch rebuilds the loan as fha_base * (1 +
    FHA_UFMIP_RATE), so the upfront premium inside it is fha_base *
    FHA_UFMIP_RATE -- but the code preferred the pipeline's ufmip_amount,
    which was computed against the pipeline's own base, the very figure this
    branch exists to replace. The Liabilities rows then stopped summing to the
    loan.
    """

    def _derived(self):
        import inspect

        from sales_app.services import UserFinancialStatus

        source = inspect.getsource(UserFinancialStatus)
        i = source.index("elif self.fha_details is not None:")
        return source[i : source.index("# A real quote beats every derived figure", i)]

    def test_it_computes_the_premium_from_its_own_base(self):
        derived = self._derived()
        self.assertIn("self.fha_ufmip = fha_upfront_mip(fha_base)", derived)

    def test_it_no_longer_prefers_the_pipeline_figure(self):
        derived = self._derived()
        self.assertNotIn("pipeline_ufmip", derived)
        self.assertNotIn("pipeline_mip", derived)

    def test_the_premium_equals_what_the_loan_grew_by(self):
        """Stated as arithmetic: loan = base * (1 + rate), so the financed
        premium is base * rate and the row must print exactly that."""
        from sales_app.services import FHA_UFMIP_RATE, fha_upfront_mip

        base = 412_345.67
        financed = base * (1 + FHA_UFMIP_RATE) - base
        self.assertAlmostEqual(fha_upfront_mip(base), round(financed, 2), places=2)


class TheRateAndDurationShareOneTierTests(SimpleTestCase):
    """Review: "the rate and duration can come from different sources on the
    frozen path."

    They could. The pipeline carries a rate and no duration; the chart carries
    both. Taking one from each describes a loan that does not exist -- 0.50%
    runs 11 years at or below 90% LTV and for the life of the loan above it.

    EXSTNGIMPL-364 settled it: Salvador, "the grid wins. Use the pipeline
    value only when the grid can't compute." Both now come from the chart, so
    they share a tier by construction.

    Driven through the class rather than read out of its source: these were
    assertions about code text, and they failed on this change while the
    behaviour they describe was intact.
    """

    def _built(self, annual_mip_rate):
        from sales_app.services import UserFinancialStatus
        from sales_app.tests.test_va_funding_fee import _fha_data

        with _fha_pipeline_row() as row:
            row.annual_mip_rate = annual_mip_rate
            return UserFinancialStatus(_fha_data())

    def test_the_rate_and_duration_come_from_one_tier(self):
        """Whatever the pipeline says, both are the chart's."""
        for pipeline_rate in (0.55, 0.75, 0.15, None):
            with self.subTest(pipeline_rate=pipeline_rate):
                ufs = self._built(pipeline_rate)
                expected_rate, expected_duration = fha_annual_mip_rate(
                    300_000.0,
                    300_000.0 / float(ufs.financial_data["homeMarketValue"]),
                    ufs.financial_data["newTermWithGoodloan"],
                )
                self.assertEqual(ufs.fha_annual_mip_rate, expected_rate)
                self.assertEqual(ufs.fha_mip_duration, expected_duration)

    def test_a_disagreeing_pipeline_rate_does_not_win(self):
        """It used to, and the duration was then left unknown."""
        ufs = self._built(0.75)  # a tier the chart would not pick here
        self.assertNotEqual(ufs.fha_annual_mip_rate, 0.0075)
        self.assertIsNotNone(ufs.fha_mip_duration)

    def test_the_duration_follows_the_hud_eleven_year_rule(self):
        """Salvador: "MIP stops after 11 years when LTV is 90% or less"."""
        ufs = self._built(0.55)
        ltv = 300_000.0 / float(ufs.financial_data["homeMarketValue"])
        expected = MIP_ELEVEN_YEARS if ltv <= 0.90 else MIP_LIFE_OF_LOAN
        self.assertEqual(ufs.fha_mip_duration, expected)


class TheTermIsInMonthsTests(SimpleTestCase):
    """Review: "data[48] is assumed to be the term in months, and I couldn't
    verify that from the diff."

    It is. new_term_with_goodloan is 360 on all 229,069 financial_status rows,
    and the same index is what amortisation passes as total_periods. Both call
    sites now name it `term_months` rather than leaving the reader to infer
    it, and this pins the unit the chart depends on.
    """

    def test_both_call_sites_name_the_unit(self):
        import inspect

        from sales_app.services import UserFinancialStatus

        source = inspect.getsource(UserFinancialStatus)
        self.assertEqual(source.count("term_months = data[48]"), 2)
        self.assertIn(
            "fha_annual_mip_rate(\n                    pipeline_base, frozen_ltv, term_months\n                )",
            source,
        )

    def test_the_chart_reads_it_as_months(self):
        """360 months is a 30-year loan and must land in the long-term table;
        180 is 15 years and must not."""
        from sales_app.services import fha_annual_mip_rate

        long_rate, _ = fha_annual_mip_rate(300_000, 0.80, 360)
        short_rate, _ = fha_annual_mip_rate(300_000, 0.80, 180)
        self.assertEqual(long_rate, 0.0050)
        self.assertEqual(short_rate, 0.0015)


@contextmanager
def _fha_pipeline_row(base_loan=300_000.0, new_loan=305_250.0):
    """An FHA client the pipeline HAS priced, so the premium path really runs.

    _mocked_db in test_va_funding_fee forces FhaCalculation to return None, so
    every client it builds leaves fha_ufmip at 0 and the FHA branches never
    execute. That is why the tests above reach for the source text. This gives
    the engine a row instead, so the UFMIP fix can be asserted on the figures
    the client would actually be quoted.
    """
    row = SimpleNamespace(
        new_offered_loan_amount=new_loan,
        base_loan_amount=base_loan,
        ufmip_amount=round(base_loan * FHA_UFMIP_RATE, 2),
        monthly_mip=137.5,
        annual_mip_rate=0.55,  # a PERCENT on this row, not a decimal
        fha_limit=1_000_000.0,
        county_name="TEST",
        loan_capped=False,
    )
    with patch("sales_app.services.FinancialMetrics") as mock_fm:
        mock_fm.objects.filter.return_value.values_list.return_value.order_by.return_value = (
            []
        )
        with patch("sales_app.services.FhaCalculation") as mock_fha:
            mock_fha.objects.filter.return_value.first.return_value = row
            with patch(
                "sales_app.services.soft_pull_heloc_totals_from_entries",
                return_value=None,
            ), patch(
                "sales_app.services.property_estimated_value", return_value=None
            ), patch(
                "sales_app.services.get_base_rate", return_value=0.0675
            ), patch(
                "sales_app.services.get_cpi_data_for_year", return_value={}
            ):
                yield row


class TheFinancedUfmipIsNotExistingDebtTests(SimpleTestCase):
    """EXSTNGIMPL-384 item 2.

    "Current interest" is the split of the payment the client is making TODAY.
    The UFMIP is financed into the NEW loan, so it is not money they owe yet
    -- but debt_being_refinanced was new_loan_amount minus the VA fee and the
    closing costs only, so for an FHA client it still carried the UFMIP.
    Current interest read high and current principal low by the same amount,
    on about 6,300 live FHA clients. 293 recorded the defect and left it for
    this ticket.

    The ticket's example: on a $300,000 base loan the $5,250 UFMIP overstates
    current interest by about $26 a month at 6%.
    """

    BASE = 300_000.0
    RATE = 6.0

    def test_the_ticket_example_is_the_arithmetic(self):
        ufmip = fha_upfront_mip(self.BASE)
        self.assertEqual(ufmip, round(self.BASE * FHA_UFMIP_RATE, 2))
        monthly_overstatement = ufmip * (self.RATE / 100) / 12
        self.assertAlmostEqual(monthly_overstatement, 26.25, places=2)

    def test_the_engine_excludes_the_ufmip_from_current_debt(self):
        """Driven through UserFinancialStatus, because the defect was in how
        one expression there was composed, not in any helper."""
        from sales_app.services import UserFinancialStatus
        from sales_app.tests.test_va_funding_fee import _fha_data

        with _fha_pipeline_row():
            ufs = UserFinancialStatus(_fha_data())

        self.assertGreater(
            float(ufs.fha_ufmip or 0), 0, "fixture must be on the FHA premium path"
        )
        implied = float(ufs.first_month_interest_payment_current) / (
            float(ufs.financial_data.get("mortgageCurrentRate")) / 100 / 12
        )
        expected = (
            float(ufs.new_loan_amount)
            - float(ufs.va_funding_fee or 0)
            - float(ufs.fha_ufmip or 0)
            - float(ufs.estimated_closing_cost or 0)
        )
        self.assertAlmostEqual(implied, expected, places=2)

    def test_the_old_expression_would_have_overstated_it(self):
        """The control: without subtracting the UFMIP the implied debt is
        higher by exactly the premium, which is the reported defect."""
        from sales_app.services import UserFinancialStatus
        from sales_app.tests.test_va_funding_fee import _fha_data

        with _fha_pipeline_row():
            ufs = UserFinancialStatus(_fha_data())

        implied = float(ufs.first_month_interest_payment_current) / (
            float(ufs.financial_data.get("mortgageCurrentRate")) / 100 / 12
        )
        old_expression = (
            float(ufs.new_loan_amount)
            - float(ufs.va_funding_fee or 0)
            - float(ufs.estimated_closing_cost or 0)
        )
        self.assertAlmostEqual(old_expression - implied, float(ufs.fha_ufmip), places=2)
