"""
EXSTNGIMPL-160 part A: reconcile the two dates we hold for one mortgage.

Background
----------
We store two start dates for the same loan and they come from different places:

* ``original_loan_date`` <- ``MTG_DATE`` on the purchased lead list. It is
  **title** data: when the loan was *recorded* at the county. It carries a real
  day -- only 3.7% of values fall on the 1st, which is the natural rate.
* ``va_loan_date`` <- ``VAMTGDATE`` on the same list. It is **credit** data:
  when the loan was *originated*. It has no day at all. 100% of the raw vendor
  values are the 1st of the month, which is ordinary credit-tradeline
  precision, so the day is ours to supply, not theirs.

The ticket asks that the two "always match". Taken literally that is
unbuildable: on prod 2026-09-18 they matched exactly for 375 of 89,462
clients, because one field keeps the day and the other cannot.

George Kartozia settled the rule on 2026-09-18: title records when the loan was
recorded, credit when it was originated, and **where they genuinely disagree
credit wins, with a flag**. jane settled the rest on comment 17282: correct
where we can verify, flag otherwise, and never block a quote.

Why 24 months
-------------
Gap between the two dates across all 89,462 clients holding both:

    0-1 month    65.04%   <- same loan; the credit day is simply absent
    1-2 months   19.07%   <- same loan; recording lags origination
    2-6 months    6.13%
    6-12 months   1.70%
    1-2 years     1.73%
    2-3 years     1.40%
    3-5 years     2.64%
    5+ years      2.29%

84.1% sits inside two months and there is no valley after it -- the tail is
flat. So the threshold is not a natural boundary in the data, it is a choice
about where we are willing to act, and it is set at the only cohort whose
answer was actually validated: the 5,668 clients more than two years apart.
The 8,550 in the 2-month-to-2-year band are deliberately left alone. A gap that
small moves the remaining term by at most two years out of thirty, and nothing
verifies which side is right.

Which date is right when they do disagree
-----------------------------------------
Neither date can adjudicate the other. Both can be checked against a number
**neither source supplied**: the balance the client actually owes. Run the loan
forward from each candidate start (original amount, rate, term) and keep the
one whose projected balance lands closer to the real one.

Measured over the 1,000 credit-older clients the test could evaluate:

    credit (the older date) predicted better   616  (62%)
    title predicted better                     293  (29%)
    too close to call                           91  ( 9%)

So credit wins about 2:1 even when it is the *older* date, which is what
retired the theory that a credit date behind the title date meant a
refinanced-away prior loan. It is not clean enough to apply blind, though:
title is genuinely right about 29% of the time. The test therefore gates
George's rule rather than overruling it -- where the balance says title, we
decline to correct and raise it for a human instead.

The test is a scheduled-amortization model against a reported balance, so
extra payments, recasts and escrow noise blur it. It is evidence, not proof,
which is why it can only ever *withhold* a correction, never invent a date.
"""

from datetime import datetime

from django.test import SimpleTestCase, TestCase

from sales_app import provenance
from sales_app.services import (
    LOAN_DATE_BALANCE_TIE_FRACTION,
    LOAN_DATE_DISAGREEMENT_MONTHS,
    loan_date_supported_by_balance,
    loan_dates_disagree,
    projected_loan_balance,
    resolve_effective_loan_date,
)
from sales_app.tests.test_services import (
    _level2_combined_data_list,
    _mock_user_financial_status_db_dependencies,
)


def _months_ago(months):
    """A YYYYMMDD string exactly ``months`` whole months before today."""
    today = datetime.today()
    total = today.year * 12 + (today.month - 1) - months
    return "%04d%02d01" % (total // 12, total % 12 + 1)


class LoanDatesDisagreeTests(SimpleTestCase):
    """Is this one loan written down twice, or two different loans?"""

    def test_a_missing_day_is_not_a_disagreement(self):
        """Client 227620 Wendell Massey: recorded 8 Sep 2020, originated Aug 2020.

        One loan. The credit field simply has no day, and recording trails
        origination by a few weeks. This is the 84% case.
        """
        self.assertFalse(loan_dates_disagree("20200908", "20200801"))

    def test_twenty_years_apart_is_a_disagreement(self):
        """Client 216091 Armando Garcia: title says 2002, credit says Jan 2022.

        Public records confirm a new loan in January 2022, so we are modelling
        his mortgage as twenty years further through its life than it is.
        """
        self.assertTrue(loan_dates_disagree("20020904", "20220101"))

    def test_the_threshold_is_exclusive_at_the_boundary(self):
        """Exactly ``LOAN_DATE_DISAGREEMENT_MONTHS`` apart is not yet a disagreement."""
        self.assertEqual(LOAN_DATE_DISAGREEMENT_MONTHS, 24)
        self.assertFalse(loan_dates_disagree("20220101", "20200101"))
        self.assertTrue(loan_dates_disagree("20220201", "20200101"))

    def test_direction_does_not_matter(self):
        """Credit older and credit newer are both disagreements."""
        self.assertTrue(loan_dates_disagree("20020904", "20220101"))
        self.assertTrue(loan_dates_disagree("20220101", "20020904"))

    def test_an_absent_credit_date_is_not_a_disagreement(self):
        """Two thirds of the book has no credit date at all. Silence is not conflict."""
        self.assertFalse(loan_dates_disagree("20200908", None))
        self.assertFalse(loan_dates_disagree("20200908", ""))
        self.assertFalse(loan_dates_disagree(None, "20200801"))

    def test_unreadable_dates_are_not_a_disagreement(self):
        """``combined_data_list`` substitutes 0 for every NULL before we see it."""
        self.assertFalse(loan_dates_disagree(0, "20200801"))
        self.assertFalse(loan_dates_disagree("20200908", 0))
        self.assertFalse(loan_dates_disagree("not a date", "20200801"))

    def test_the_float_tail_from_an_earlier_import_still_reads(self):
        """17,085 rows carry a '20210415.0' tail; it must not read as unusable."""
        self.assertTrue(loan_dates_disagree("20020904.0", "20220101.0"))
        self.assertFalse(loan_dates_disagree("20200908.0", "20200801.0"))


class ProjectedLoanBalanceTests(SimpleTestCase):
    """The scheduled balance of a loan part-way through its term."""

    def test_a_loan_five_years_in(self):
        """$300,000 at 6% over 30 years owes $279,163.07 after 60 payments."""
        self.assertAlmostEqual(
            projected_loan_balance(300000, 6.0, 360, 60), 279163.07, places=2
        )

    def test_a_loan_twenty_years_in(self):
        self.assertAlmostEqual(
            projected_loan_balance(300000, 6.0, 360, 240), 162010.76, places=2
        )

    def test_nothing_has_been_paid_yet(self):
        self.assertAlmostEqual(
            projected_loan_balance(300000, 6.0, 360, 0), 300000.00, places=2
        )

    def test_a_loan_past_its_term_is_paid_off(self):
        self.assertEqual(projected_loan_balance(300000, 6.0, 360, 400), 0.0)

    def test_unusable_inputs_give_no_projection(self):
        """A projection we cannot make is None, never a number we invented."""
        self.assertIsNone(projected_loan_balance(0, 6.0, 360, 60))
        self.assertIsNone(projected_loan_balance(300000, 0, 360, 60))
        self.assertIsNone(projected_loan_balance(300000, 6.0, 0, 60))
        self.assertIsNone(projected_loan_balance(None, 6.0, 360, 60))
        self.assertIsNone(projected_loan_balance("not a number", 6.0, 360, 60))


class LoanDateSupportedByBalanceTests(SimpleTestCase):
    """Which start date better predicts what the client actually owes?"""

    def test_the_older_credit_date_predicts_the_balance(self):
        """Title says 5 years in, credit says 20. He owes the 20-year figure.

        This is the 616-of-1,000 case: credit is the older date and still the
        right one.
        """
        self.assertEqual(
            loan_date_supported_by_balance(
                title_loan_date=_months_ago(60),
                credit_loan_date=_months_ago(240),
                loan_amount=300000,
                annual_rate_pct=6.0,
                term_months=360,
                current_balance=162010.76,
            ),
            "credit",
        )

    def test_the_title_date_predicts_the_balance(self):
        """Same two dates, but he owes the 5-year figure. Credit must not win.

        The 293-of-1,000 case, where applying George's rule blind would age the
        loan by fifteen years against the balance on file.
        """
        self.assertEqual(
            loan_date_supported_by_balance(
                title_loan_date=_months_ago(60),
                credit_loan_date=_months_ago(240),
                loan_amount=300000,
                annual_rate_pct=6.0,
                term_months=360,
                current_balance=279163.07,
            ),
            "title",
        )

    def test_two_dates_that_predict_equally_well_are_a_tie(self):
        """A balance halfway between the two projections cannot choose.

        Within ``LOAN_DATE_BALANCE_TIE_FRACTION`` the margin is noise, not a
        verdict, so the balance declines to answer rather than picking the
        nearer by a hair.
        """
        self.assertEqual(LOAN_DATE_BALANCE_TIE_FRACTION, 0.02)
        midpoint = (279163.07 + 162010.76) / 2
        self.assertEqual(
            loan_date_supported_by_balance(
                title_loan_date=_months_ago(60),
                credit_loan_date=_months_ago(240),
                loan_amount=300000,
                annual_rate_pct=6.0,
                term_months=360,
                current_balance=midpoint,
            ),
            "tie",
        )

    def test_a_balance_above_the_original_amount_cannot_be_judged(self):
        """1,031 of the disagreeing clients owe more than they ever borrowed.

        Impossible, so the amount underpinning both projections is not
        trustworthy and neither projection means anything.
        """
        self.assertIsNone(
            loan_date_supported_by_balance(
                title_loan_date=_months_ago(60),
                credit_loan_date=_months_ago(240),
                loan_amount=300000,
                annual_rate_pct=6.0,
                term_months=360,
                current_balance=400000,
            )
        )

    def test_a_missing_rate_or_amount_cannot_be_judged(self):
        """1,579 of them carry no loan amount or no rate at all."""
        self.assertIsNone(
            loan_date_supported_by_balance(
                title_loan_date=_months_ago(60),
                credit_loan_date=_months_ago(240),
                loan_amount=300000,
                annual_rate_pct=None,
                term_months=360,
                current_balance=162010.76,
            )
        )
        self.assertIsNone(
            loan_date_supported_by_balance(
                title_loan_date=_months_ago(60),
                credit_loan_date=_months_ago(240),
                loan_amount=None,
                annual_rate_pct=6.0,
                term_months=360,
                current_balance=162010.76,
            )
        )
        self.assertIsNone(
            loan_date_supported_by_balance(
                title_loan_date=_months_ago(60),
                credit_loan_date=_months_ago(240),
                loan_amount=300000,
                annual_rate_pct=6.0,
                term_months=360,
                current_balance=0,
            )
        )

    def test_an_unreadable_date_cannot_be_judged(self):
        self.assertIsNone(
            loan_date_supported_by_balance(
                title_loan_date=0,
                credit_loan_date=_months_ago(240),
                loan_amount=300000,
                annual_rate_pct=6.0,
                term_months=360,
                current_balance=162010.76,
            )
        )


class ResolveEffectiveLoanDateTests(SimpleTestCase):
    """The rule the engine actually consumes: which date, and do we flag it?"""

    def _resolve(self, title, credit, balance=162010.76, amount=300000, rate=6.0):
        return resolve_effective_loan_date(
            title_loan_date=title,
            credit_loan_date=credit,
            loan_amount=amount,
            annual_rate_pct=rate,
            term_months=360,
            current_balance=balance,
        )

    def test_dates_that_agree_are_left_exactly_as_they_are(self):
        """The 84% case. The title date keeps its day and nothing is flagged."""
        self.assertEqual(
            self._resolve("20200908", "20200801"), ("20200908", "agree")
        )

    def test_a_client_with_no_credit_date_is_untouched(self):
        """Two thirds of the book. Nothing to reconcile, nothing to flag."""
        self.assertEqual(self._resolve("20200908", None), ("20200908", "agree"))

    def test_the_credit_date_wins_when_the_balance_backs_it(self):
        """George's rule, applied only where the balance test verifies it."""
        title, credit = _months_ago(60), _months_ago(240)
        self.assertEqual(
            self._resolve(title, credit, balance=162010.76), (credit, "corrected")
        )

    def test_the_credit_date_wins_a_tie(self):
        """Where the balance cannot choose between them, George's rule decides."""
        title, credit = _months_ago(60), _months_ago(240)
        midpoint = (279163.07 + 162010.76) / 2
        self.assertEqual(
            self._resolve(title, credit, balance=midpoint), (credit, "corrected")
        )

    def test_the_title_date_is_kept_when_the_balance_contradicts_credit(self):
        """The 293-of-1,000 case: flagged for a human, never silently aged."""
        title, credit = _months_ago(60), _months_ago(240)
        self.assertEqual(
            self._resolve(title, credit, balance=279163.07), (title, "review")
        )

    def test_a_disagreement_we_cannot_verify_is_flagged_not_corrected(self):
        """jane's rule: correct where we can verify, flag otherwise.

        The ~2,600 clients with an impossible balance, or no amount or rate to
        test against, keep the date they have and go to a human.
        """
        title, credit = _months_ago(60), _months_ago(240)
        self.assertEqual(
            self._resolve(title, credit, balance=400000), (title, "review")
        )
        self.assertEqual(
            self._resolve(title, credit, rate=None), (title, "review")
        )
        self.assertEqual(
            self._resolve(title, credit, amount=None), (title, "review")
        )

    def test_the_verdict_vocabulary_is_exactly_three_values(self):
        """Callers switch on this string, so the vocabulary must not grow silently."""
        title, credit = _months_ago(60), _months_ago(240)
        self.assertEqual(
            {
                self._resolve("20200908", "20200801")[1],
                self._resolve(title, credit, balance=162010.76)[1],
                self._resolve(title, credit, balance=279163.07)[1],
            },
            {"agree", "corrected", "review"},
        )

    def test_a_correction_never_invents_a_day(self):
        """The credit date is adopted as it stands, on the 1st.

        Borrowing the title date's day would be fabricating: past two years
        apart these are different loans, so that day belongs to another event.
        """
        title, credit = _months_ago(60), _months_ago(240)
        effective, verdict = self._resolve(title, credit, balance=162010.76)
        self.assertEqual(verdict, "corrected")
        self.assertTrue(effective.endswith("01"))
        self.assertEqual(effective, credit)


class EngineUsesTheEffectiveLoanDateTests(TestCase):
    """The remaining term is what a wrong loan date actually damages."""

    def _engine(self, title, credit, balance=162010.76):
        from sales_app.services import UserFinancialStatus

        data = _level2_combined_data_list()
        data[23] = balance  # mortgageOverallBalance
        data[24] = 300000  # originalLoanAmount
        data[29] = title  # original_loan_date  (title: when recorded)
        data[30] = credit  # va_loan_date       (credit: when originated)
        data[31] = 6.0  # mortgageCurrentRate
        data[32] = 360  # mortgageTermLength
        with _mock_user_financial_status_db_dependencies():
            return UserFinancialStatus(data)

    def test_a_corrected_client_gets_the_term_of_the_credit_loan(self):
        """Twenty years in, not five. This is the whole point of part A.

        Client 216091 Armando Garcia in miniature: the title date would leave
        him 300 months to run when he really has 120.
        """
        ufs = self._engine(_months_ago(60), _months_ago(240), balance=162010.76)
        self.assertEqual(ufs.loan_date_verdict, "corrected")
        self.assertEqual(ufs.remaining_term_for_the_current_mortgage, 120)

    def test_an_agreeing_client_is_unchanged(self):
        """93.58% of clients holding both dates. Their term must not move."""
        ufs = self._engine(_months_ago(60), _months_ago(61), balance=279163.07)
        self.assertEqual(ufs.loan_date_verdict, "agree")
        self.assertEqual(ufs.remaining_term_for_the_current_mortgage, 300)

    def test_a_client_with_no_credit_date_is_unchanged(self):
        """The default state for two thirds of the book."""
        ufs = self._engine(_months_ago(60), 0, balance=279163.07)
        self.assertEqual(ufs.loan_date_verdict, "agree")
        self.assertEqual(ufs.remaining_term_for_the_current_mortgage, 300)

    def test_a_flagged_client_keeps_the_term_they_already_had(self):
        """Flagged, never blocked, and never silently aged.

        The balance backs the title date, so George's rule is withheld and the
        quote is exactly what it was before part A shipped.
        """
        ufs = self._engine(_months_ago(60), _months_ago(240), balance=279163.07)
        self.assertEqual(ufs.loan_date_verdict, "review")
        self.assertEqual(ufs.remaining_term_for_the_current_mortgage, 300)

    def test_the_verdict_travels_with_the_figures(self):
        """The dot is derived live from this marker, so it must be published."""
        ufs = self._engine(_months_ago(60), _months_ago(240), balance=162010.76)
        self.assertEqual(ufs.financial_data["loanDateVerdict"], "corrected")


class LoanDateProvenanceTests(SimpleTestCase):
    """The dot on the loan date, per EXSTNGIMPL-315's rules.

    The field renders under the label "Recording Date". For a corrected client
    it no longer holds one: we substituted the originated date on the strength
    of a model. For a flagged client we hold two contradictory dates and cannot
    say which is right. Neither is plain sourced data, and showing them with
    the same confidence as an unambiguous date is the exact false confidence
    315 exists to remove.
    """

    def _provenance(self, verdict):
        data = {"originalLoanDate": "2020-09-08"}
        if verdict is not None:
            data["loanDateVerdict"] = verdict
        return provenance.resolve("originalLoanDate", data)

    def test_an_agreeing_client_stays_sourced(self):
        """93.58% of clients. Nothing about their dot changes."""
        self.assertIs(self._provenance("agree"), provenance.FILE)

    def test_a_corrected_client_is_marked_not_plainly_sourced(self):
        self.assertIs(self._provenance("corrected"), provenance.ESTIMATED)

    def test_a_flagged_client_is_marked_not_plainly_sourced(self):
        self.assertIs(self._provenance("review"), provenance.ESTIMATED)

    def test_a_payload_with_no_verdict_is_unchanged(self):
        """Every caller that predates part A must keep its old dot."""
        self.assertIs(self._provenance(None), provenance.FILE)

    def test_a_blank_date_is_still_unavailable(self):
        """A verdict must not promote a field we hold nothing for."""
        self.assertIs(
            provenance.resolve(
                "originalLoanDate",
                {"originalLoanDate": "", "loanDateVerdict": "review"},
            ),
            provenance.UNAVAILABLE,
        )

    def test_the_marker_is_never_rendered_to_a_person(self):
        """315's rule: nothing outside provenance.py describes a source.

        The verdict is an internal marker like ``lenderSource``. It carries no
        label, so it cannot leak into a page or a PDF through the dot.
        """
        self.assertNotIn("loanDateVerdict", provenance.FIELD_PROVENANCE)
        self.assertNotIn("loanDateVerdict", provenance.COMPUTED_FROM)
        self.assertIsNone(
            provenance.resolve("loanDateVerdict", {"loanDateVerdict": "review"})
        )
