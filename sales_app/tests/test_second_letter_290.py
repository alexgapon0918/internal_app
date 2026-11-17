"""EXSTNGIMPL-290: what the second letter's new pages promise a client.

Two figure bugs reached review, and both were of the same kind -- the
arithmetic was right and the sentence around it was not. These are the tests
that would have caught them.

Also covers the DSCR branch of prepare_book_context, which had none: it is the
only thing that puts dscr_book's summaries in front of a client, and one of
its arguments decides whether two rows of page 3 print figures or em dashes.
"""

import re
import unittest
from unittest import mock

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from sales_app import dscr_book, figures


# EXSTNGIMPL-290 review. The fixtures used to share one _BASE of rate and
# payment figures and then override the reduction on top, which let
# BETTER_PAYMENT claim a $611 saving while the very same dict showed the rate
# going 3.73% -> 6.25% and the payment going $1,948 -> $2,272. A fixture that
# contradicts itself cannot tell you whether the page is honest.
#
# Each client is now built from the four facts that define it -- the two rates
# and the two P&I payments -- and everything the page can cross-check is
# derived from those, using the engine's own relationships:
#
#   reduction  = current P&I - new P&I            (like-for-like, no escrow)
#   with-escrow payments add monthly_escrow to each side
#   two deferred payments = (current P&I + escrow) * 2
#   cash at closing       = two deferred + escrow * 5   (services.py)
#   first-year impact     = reduction * 12 + cash       (services.py)
#
# paymentReduction -- the figure the engine has always shipped -- defaults to
# the like-for-like one and is overridden only where the point of the fixture
# is that the two disagree.
def _irrrl_client(
    *,
    current_rate,
    new_rate,
    current_pi,
    new_pi,
    escrow=387.18,
    non_mortgage=934.82,
    payment_reduction=None,
):
    reduction = current_pi - new_pi
    two_deferred = (current_pi + escrow) * 2
    cash = two_deferred + escrow * 5
    return {
        # Left as a constant: the rate band test needs a blended rate that is
        # not the mortgage rate, which is the bug it guards.
        "currentBlendedRate": 0.05746,
        "irrrlCurrentRate": current_rate,
        "newRateGoodLoan": new_rate,
        "totalMonthlyPayment": current_pi + escrow + non_mortgage,
        "newPaymentGoodLoanNoEscrow": new_pi,
        "newMortgagePaymentGoodLoan": new_pi + escrow,
        "currentHousingPayment": current_pi + escrow,
        "estimatedMonthlyEscrow": escrow,
        "twoDeferredPayments": two_deferred,
        "cashBenefitDeferredPayment5Escrows": cash,
        "irrrlMortgagePaymentChange": reduction,
        "paymentReduction": (
            reduction if payment_reduction is None else payment_reduction
        ),
        "firstYearFinancialImpactIrrrl": reduction * 12 + cash,
    }


# 205287's shape: the rate rises and the house payment rises with it. The
# shipped paymentReduction is its real -$28.26, which nets the client's
# consumer debt in and so understates how much worse the house payment gets.
WORSE_PAYMENT = _irrrl_client(
    current_rate=0.0373,
    new_rate=0.0625,
    current_pi=1561.12,
    new_pi=1884.55,
    payment_reduction=-28.255057972365194,
)
# A client the letter may genuinely congratulate: the rate falls and so does
# the payment. Nothing is overridden -- every figure agrees.
BETTER_PAYMENT = _irrrl_client(
    current_rate=0.0625,
    new_rate=0.0499,
    current_pi=2172.51,
    new_pi=1561.12,
)
# The case that matters most, and the only one that needs an override: the
# shipped figure says +$611 while the house payment actually rises $323.
# 205319 and 205307 are both really like this.
SIGN_FLIPPED = _irrrl_client(
    current_rate=0.0373,
    new_rate=0.0625,
    current_pi=1561.12,
    new_pi=1884.55,
    payment_reduction=611.39,
)

# A client the letter may congratulate, whose two figures still disagree
# about HOW MUCH. The gate is satisfied either way, so only the printed
# number can reveal which figure the page read: the house payment improves by
# $611 while the shipped figure, netting in consumer debt, claims $950.
OVERSTATED = _irrrl_client(
    current_rate=0.0625,
    new_rate=0.0499,
    current_pi=2172.51,
    new_pi=1561.12,
    payment_reduction=950.00,
)

NO_BENEFIT = "No benefit at current rates"


def _hooked(html, name):
    """The printed text of every data-figure hook called ``name``."""
    return re.findall(r'data-figure="%s">([^<]*)<' % name, html)


def _render_irrrl_page3(calculated):
    return render_to_string(
        "partials/second_letter/irrrl_rate_reduction.html",
        {
            "calculated_data": figures.with_display({"calculatedData": calculated}),
            "print_copy": {"product_name": "VA Loan"},
            "irrrl_timeline_months": ["September", "October", "November", "December"],
            "user": {},
            "has_cognito_account": False,
        },
    )


class FirstYearImpactIsGatedOnTheReductionTests(SimpleTestCase):
    """The card says "payment savings + liquidity". Half of that has to be true.

    Gating on the total alone let 205287's letter print a first-year figure
    beside "payment savings + liquidity" on the same page as a timeline card
    reading "No benefit" about the very payment it claimed savings on. The
    cash returned at closing is large enough to keep that total positive
    ($1,951 here) while the payment itself gets $323/mo worse.
    """

    def test_a_worse_payment_suppresses_the_figure(self):
        html = _render_irrrl_page3(WORSE_PAYMENT)
        self.assertNotIn("$1,951", html)
        self.assertIn(NO_BENEFIT, html)

    def test_a_better_payment_still_prints_it(self):
        html = _render_irrrl_page3(BETTER_PAYMENT)
        self.assertIn("$14,392", html)

    def test_the_total_alone_would_not_have_caught_it(self):
        """Guards the reason for the gate, not just its effect.

        If someone later simplifies the condition back to the total, this
        fails: the total is positive for this client.
        """
        self.assertGreater(WORSE_PAYMENT["firstYearFinancialImpactIrrrl"], 0)
        self.assertLess(WORSE_PAYMENT["paymentReduction"], 0)


class ExpansionCardPrintsTheGainTests(SimpleTestCase):
    """ "+$2.3M" on a portfolio that grew by $1M is not a rounding problem."""

    PORTFOLIO = {"investment_totals": {"value": 1300000, "door_count": 4, "rent": 9770}}
    CASH = {"cash_in_hand": 186448}

    def test_value_added_is_the_doors_not_the_portfolio(self):
        e = dscr_book.expansion_summary(self.PORTFOLIO, self.CASH)
        self.assertEqual(e["doors_affordable"], 4)
        self.assertEqual(e["value_added"], dscr_book.DSCR_DOOR_PRICE * 4)
        self.assertEqual(e["portfolio_value_after"], 1300000 + e["value_added"])
        self.assertLess(e["value_added"], e["portfolio_value_after"])

    def test_value_added_survives_an_unpriced_portfolio(self):
        """No county value for the portfolio still leaves the gain knowable."""
        e = dscr_book.expansion_summary(
            {"investment_totals": {"door_count": 4}}, self.CASH
        )
        self.assertEqual(e["value_added"], dscr_book.DSCR_DOOR_PRICE * 4)
        self.assertIsNone(e["portfolio_value_after"])

    def test_no_cash_means_no_gain_rather_than_zero(self):
        e = dscr_book.expansion_summary(self.PORTFOLIO, {})
        self.assertIsNone(e["value_added"])
        self.assertIsNone(e["portfolio_value_after"])


class DscrBookContextTests(SimpleTestCase):
    """prepare_book_context's DSCR branch.

    Patched rather than run against a client, so it asserts the wiring: which
    keys land in the context, that nothing is queried for other client types,
    and that the letter prints the DSCR dashboard's plan (plan_context) rather
    than pricing a cash flow of its own off the consumer engine's
    newRateGoodLoan -- the parity check's rule that every DSCR surface shows
    the same figures.
    """

    KEYS = (
        "dscr_portfolio",
        "dscr_cash",
        "dscr_cashflow",
        "dscr_tax",
        "dscr_expansion",
    )

    def _run(self, variant, rate=0.0675):
        from sales_app.utils import pdf_utils

        context = {
            "print_variant": variant,
            "calculated_data": {
                "calculatedData": {"newRateGoodLoan": rate},
                "financialData": {"propertyTaxes": 400},
            },
        }
        calls = {}

        def fake_plan(user_id, calculated_data=None):
            calls["plan"] = (user_id, calculated_data)
            return {
                "dscr_portfolio": {"has_portfolio": True},
                "dscr_debts": [],
                "dscr_terms": {"rate": 0.07125},
                "dscr_cashflow": {"cash_flow_new": 1},
                "dscr_cash": {"cash_in_hand": 2},
            }

        def fake_expansion(summary, cash_available=None):
            calls["expansion_cash"] = cash_available
            return {"value_added": 4}

        with mock.patch.object(
            dscr_book, "plan_context", side_effect=fake_plan
        ), mock.patch.object(
            dscr_book, "cashflow_summary", side_effect=AssertionError("own cash flow")
        ), mock.patch.object(
            dscr_book, "tax_deduction_summary", return_value={"deductible_new": 3}
        ), mock.patch.object(
            dscr_book, "expansion_summary", side_effect=fake_expansion
        ):
            pdf_utils._attach_dscr_book_context(context, 283262)
        return context, calls

    def test_a_dscr_client_gets_every_summary(self):
        context, _ = self._run("dscr")
        for key in self.KEYS:
            self.assertIn(key, context, f"{key} missing from a DSCR context")

    def test_no_other_variant_pays_for_the_query(self):
        for variant in ("va", "fha", "conventional", None):
            with self.subTest(variant=variant):
                context, calls = self._run(variant)
                self.assertNotIn("plan", calls)
                for key in self.KEYS:
                    self.assertNotIn(key, context)

    def test_the_letter_prints_the_dashboard_plan(self):
        context, calls = self._run("dscr")
        self.assertEqual(calls["plan"][0], 283262)
        self.assertEqual(context["dscr_cashflow"], {"cash_flow_new": 1})
        self.assertEqual(context["dscr_cash"], {"cash_in_hand": 2})
        self.assertEqual(context["dscr_terms"], {"rate": 0.07125})

    def test_expansion_counts_the_plan_s_cash(self):
        _, calls = self._run("dscr")
        self.assertEqual(calls["expansion_cash"], {"cash_in_hand": 2})

    def test_the_consumer_rate_does_not_price_the_letter(self):
        """A missing consumer rate changes nothing: the plan prices DSCR."""
        context, _ = self._run("dscr", rate=None)
        self.assertEqual(context["dscr_cashflow"], {"cash_flow_new": 1})


class DscrSummariesStayConsistentTests(unittest.TestCase):
    """Page 3 and page 4 count the same expansion.

    Page 3 prints current_doors and doors_after; page 4 prints the doors
    added. They have to be the same arithmetic or the spread contradicts
    itself across a fold.
    """

    def test_doors_after_is_current_plus_added(self):
        e = dscr_book.expansion_summary(
            {"investment_totals": {"value": 1300000, "door_count": 4, "rent": 9770}},
            {"cash_in_hand": 186448},
        )
        self.assertEqual(e["doors_after"], e["current_doors"] + e["doors_affordable"])

    def test_the_yearly_rent_is_twelve_times_the_monthly(self):
        e = dscr_book.expansion_summary(
            {"investment_totals": {"value": 1300000, "door_count": 4, "rent": 9770}},
            {"cash_in_hand": 186448},
        )
        self.assertEqual(e["rent_added_yearly"], e["rent_added"] * 12)


class IrrrlScheduleTests(unittest.TestCase):
    """EXSTNGIMPL-290 review: the timeline ran a month in the past.

    At today + 2 a letter dated 16 October 2026 showed closing in September
    and named October -- already due -- as a payment the client would skip.

    The sequence the product actually follows: close EARLY in a month, skip
    the payment due that same month (closing before the 15th rolls it into the
    payoff) and the one after, so the first new payment is two months after
    closing. Fixed dates rather than today's, or the test says nothing on any
    other day of the year.
    """

    def _s(self, y, m, d):
        from sales_app.utils.pdf_utils import irrrl_schedule
        import datetime

        return irrrl_schedule(datetime.date(y, m, d))

    def test_the_review_s_worked_example(self):
        """16 Oct -> close early November, skip Nov and Dec, pay January."""
        s = self._s(2026, 10, 16)
        self.assertEqual(
            s["irrrl_timeline_months"],
            ["Early November", "November", "December", "January"],
        )
        self.assertEqual(s["skipped_payment_months"], "November and December")
        self.assertEqual(s["payment_month"], "January")

    def test_closing_shares_its_month_with_the_first_skipped_payment(self):
        """The payment skipped first is the one due in the closing month."""
        for month in range(1, 13):
            with self.subTest(month=month):
                s = self._s(2026, month, 10)
                closing = s["irrrl_timeline_months"][0]
                first_skipped = s["irrrl_timeline_months"][1]
                self.assertEqual(closing, f"Early {first_skipped}")
                self.assertTrue(s["skipped_payment_months"].startswith(first_skipped))

    def test_the_first_new_payment_is_two_months_after_closing(self):
        for month in range(1, 13):
            with self.subTest(month=month):
                months = self._s(2026, month, 1)["irrrl_timeline_months"]
                # dots: closing, skipped, skipped, first payment
                self.assertEqual(len(months), 4)
                self.assertEqual(months[3], self._s(2026, month, 1)["payment_month"])

    def test_it_crosses_the_year_boundary(self):
        """December + 3 is March, not month 15."""
        s = self._s(2026, 12, 31)
        self.assertEqual(
            s["irrrl_timeline_months"],
            ["Early January", "January", "February", "March"],
        )

    def test_no_month_is_in_the_past(self):
        """The whole point of the fix: nothing named has already happened."""
        import datetime

        for day in (1, 15, 16, 28):
            with self.subTest(day=day):
                today = datetime.date(2026, 10, day)
                s = self._s(2026, 10, day)
                self.assertNotIn(today.strftime("%B"), s["irrrl_timeline_months"])
                self.assertNotIn(
                    (today - datetime.timedelta(days=40)).strftime("%B"),
                    s["irrrl_timeline_months"],
                )


def _render_dscr_page3(cashflow):
    """The DSCR page 3 partial, with only the keys it reads."""
    base = {
        "cash_flow_today": 1453,
        "cash_flow_new": 1123,
        "cash_flow_delta": -330,
        "term_current_years": None,
        "term_new_accelerated_years": 20,
    }
    base.update(cashflow)
    return render_to_string(
        "partials/second_letter/dscr_comparison.html",
        {
            "dscr_cashflow": base,
            "dscr_cash": {"cash_today": 0, "cash_in_hand": 186448},
            "dscr_tax": {"deductible_today": 12133, "deductible_new": 23800},
            "dscr_expansion": {
                "current_doors": 4,
                "doors_after": 8,
                "value_added": 1000000,
            },
            "user": {},
            "has_cognito_account": False,
        },
    )


class DscrCashFlowIsGatedTests(SimpleTestCase):
    """The GoodLoan column sits under "what stays in your account".

    A DSCR restructure borrows more, so the portfolio's cash flow can land
    BELOW today's -- 283262 goes $1,453 to $1,123. Printing the smaller
    figure in benefit blue says the opposite of what happened.
    """

    def test_a_worse_cash_flow_is_not_printed_as_the_plan(self):
        html = _render_dscr_page3({})
        self.assertNotIn("$1,123", html)
        self.assertIn(NO_BENEFIT, html)

    def test_todays_cash_flow_is_still_shown(self):
        """Only the GoodLoan side is gated; the current state is a fact."""
        self.assertIn("$1,453", _render_dscr_page3({}))

    def test_a_better_cash_flow_prints_normally(self):
        html = _render_dscr_page3({"cash_flow_new": 4600, "cash_flow_delta": 3147})
        self.assertIn("$4,600", html)

    def test_an_unchanged_cash_flow_is_not_a_benefit(self):
        """Zero counts as none, the same rule benefit_state applies."""
        html = _render_dscr_page3({"cash_flow_new": 1453, "cash_flow_delta": 0})
        self.assertIn(NO_BENEFIT, html)


class _StubRequest:
    """second_letter.html builds absolute asset URLs and one reverse()."""

    scheme = "http"

    def get_host(self):
        return "testserver"


def _render_irrrl_page4(calculated):
    """Render the whole letter and hand back page 4's markup.

    Page 4's IRRRL cards live inside second_letter.html rather than a partial,
    so there is nothing smaller to render. That is the point: the review found
    the bug here precisely because page 4 was never rendered in a test.
    """
    return render_to_string(
        "second_letter.html",
        {
            "calculated_data": figures.with_display({"calculatedData": calculated}),
            "print_copy": {"product_name": "VA Loan"},
            "is_irrrl": True,
            "user": {"user_id": 1, "first_name": "Test"},
            "request": _StubRequest(),
        },
    )


def _page4_reduction_card(html):
    """Just the Monthly Payment Reduction card out of page 4.

    The card has no id of its own, so it is cut from the start of the IRRRL
    benefits panel to the start of the card that follows it.
    """
    start = html.index("benefit-unlocked-card irrrl-benefits")
    end = html.index("Cash Returned", start)
    return html[start:end]


HEADLINE_PROMISE = "Qualified"
HEADLINE_FALLBACK = "Streamline Option"


class TheHeadlineOnlyPromisesARealReductionTests(SimpleTestCase):
    """EXSTNGIMPL-290 review.

    205287 read "Congratulations, You're Qualified For Your Rate Reduction ...
    reduce your payment" while its house payment went $2,459 to $2,662, with
    both benefit cards already saying "No benefit" lower down the same page.
    31% of level-2 clients are in that position.
    """

    def test_a_rising_payment_gets_the_fallback_headline(self):
        html = _render_irrrl_page3(WORSE_PAYMENT)
        self.assertNotIn(HEADLINE_PROMISE, html)
        self.assertIn(HEADLINE_FALLBACK, html)

    def test_the_subhead_stops_promising_a_lower_payment_too(self):
        """The headline and the line under it make the same claim."""
        html = _render_irrrl_page3(WORSE_PAYMENT)
        self.assertNotIn("reduce your payment", html)

    def test_a_real_reduction_still_gets_the_promise(self):
        html = _render_irrrl_page3(BETTER_PAYMENT)
        self.assertIn(HEADLINE_PROMISE, html)
        self.assertIn("reduce your payment", html)

    def test_it_gates_on_the_like_for_like_figure_not_the_shipped_one(self):
        """The whole point of the fix.

        paymentReduction says +$611 for this client while the house payment
        rises $323. Gating on the shipped figure would keep the promise.
        """
        html = _render_irrrl_page3(SIGN_FLIPPED)
        self.assertNotIn(HEADLINE_PROMISE, html)
        self.assertIn(HEADLINE_FALLBACK, html)


class TheRateBandComparesTheSameLoanTests(SimpleTestCase):
    """The band was showing a BLENDED rate against a mortgage rate.

    218824 reads 7.512% blended against an actual mortgage rate of 2.60%, so
    refinancing at 6.25% rendered as a reduction when the rate on that loan
    nearly triples.
    """

    def test_the_current_rate_is_the_mortgage_rate(self):
        html = _render_irrrl_page3(WORSE_PAYMENT)
        self.assertIn("3.730%", html)  # irrrlCurrentRate
        self.assertNotIn("5.746%", html)  # currentBlendedRate

    def test_both_payments_cover_the_same_costs(self):
        """House payment against house payment, escrow on both sides."""
        html = _render_irrrl_page3(WORSE_PAYMENT)
        self.assertIn("$1,948/mo", html)  # currentHousingPayment
        self.assertIn("$2,272/mo", html)  # newMortgagePaymentGoodLoan

    def test_the_badge_measures_the_two_rates_the_band_shows(self):
        """A rising rate shows no drop badge at all.

        Asserted on the markup, not on "\u2193": the template emits the HTML
        entity &darr;, so the literal arrow never appears in the output and
        an assertNotIn on it passes whatever the band does.
        """
        html = _render_irrrl_page3(WORSE_PAYMENT)
        self.assertNotIn("irrrl-rate-badge", html)

    def test_a_falling_rate_does_get_the_badge(self):
        """The other half of it: the badge is not simply never rendered.

        BETTER_PAYMENT goes 6.25% -> 4.99%, so suppressing the badge here
        would mean the band never congratulates anyone, and the test above
        would still pass.
        """
        html = _render_irrrl_page3(BETTER_PAYMENT)
        self.assertIn("irrrl-rate-badge", html)
        self.assertIn("&darr;1.260%", html)  # rates print at 3 dp


class PageFourReadsTheLikeForLikeFigureTests(SimpleTestCase):
    """EXSTNGIMPL-290 review, the second round.

    Page 3 was fixed to gate on irrrlMortgagePaymentChange while page 4 was left
    reading paymentReduction, so 205319 and 205307 got the honest fallback
    headline on page 3 and "$611 Monthly Payment Reduction" on page 4 of the
    same letter. Page 4 had no test at all, which is why.
    """

    def test_the_reduction_card_is_suppressed_when_the_payment_rises(self):
        """The mortgage row says "No benefit"; the $611 prints only under its
        own label, the total that includes the debts (2026-10-22 ruling)."""
        card = _page4_reduction_card(_render_irrrl_page4(SIGN_FLIPPED))
        self.assertEqual(_hooked(card, "irrrl_mortgage_payment_reduction"), [])
        self.assertIn(NO_BENEFIT, card)
        self.assertEqual(_hooked(card, "payment_reduction"), ["$611"])
        self.assertIn("Total monthly reduction", card)

    def test_the_first_year_card_is_suppressed_too(self):
        """Both page 4 cards, not just the one the figure names."""
        html = _render_irrrl_page4(SIGN_FLIPPED)
        self.assertNotIn("$1,951", html)

    def test_the_two_pages_agree_about_the_same_client(self):
        """The failure was a disagreement, so the test is about agreement.

        Whatever each page decides, it has to be the same decision -- that is
        what no single-page assertion could have caught.

        Scoped to the Monthly Payment Reduction card rather than the whole of
        page 4: other cards on that page legitimately say "No benefit", so a
        page-wide check passes even with the bug in place.
        """
        for client in (WORSE_PAYMENT, BETTER_PAYMENT, SIGN_FLIPPED):
            with self.subTest(reduction=client["irrrlMortgagePaymentChange"]):
                promised = client["irrrlMortgagePaymentChange"] > 0
                page3 = _render_irrrl_page3(client)
                card = _page4_reduction_card(_render_irrrl_page4(client))
                self.assertEqual(HEADLINE_PROMISE in page3, promised)
                self.assertEqual(NO_BENEFIT not in card, promised)

    def test_a_real_reduction_still_prints_on_page_four(self):
        """The gate suppresses the dishonest case, not every case."""
        html = _render_irrrl_page4(BETTER_PAYMENT)
        card = _page4_reduction_card(html)
        self.assertEqual(_hooked(card, "irrrl_mortgage_payment_reduction"), ["$611"])
        self.assertIn("$14,392", html)

    def test_the_shipped_figure_would_still_have_printed_it(self):
        """Pins the reason, so a revert to paymentReduction fails here."""
        self.assertGreater(SIGN_FLIPPED["paymentReduction"], 0)
        self.assertLess(SIGN_FLIPPED["irrrlMortgagePaymentChange"], 0)


class TheTimelinePrintsTheFigureItGatesOnTests(SimpleTestCase):
    """EXSTNGIMPL-290 review, the second round.

    The timeline card gated on irrrlMortgagePaymentChange but printed
    paymentReduction. Every other fixture has the two agreeing, so the
    mismatch was invisible: this one separates them while keeping the gate
    open, which is the only arrangement that can see it.
    """

    def test_the_timeline_prints_the_like_for_like_figure(self):
        """One label, one number: $611 is the mortgage payment, $950 the
        total with the debts, each under its own label (2026-10-22)."""
        html = _render_irrrl_page3(OVERSTATED)
        self.assertEqual(_hooked(html, "irrrl_mortgage_payment_reduction"), ["$611"])
        self.assertEqual(_hooked(html, "payment_reduction"), ["$950"])

    def test_the_card_is_still_shown_at_all(self):
        """Guards against the test above passing by suppression."""
        html = _render_irrrl_page3(OVERSTATED)
        self.assertIn("Mortgage payment reduction", html)
        self.assertIn("Total monthly reduction", html)
        self.assertNotIn(NO_BENEFIT, html)

    def test_the_two_figures_really_do_differ(self):
        """Pins the fixture's reason for existing."""
        self.assertNotEqual(
            OVERSTATED["paymentReduction"], OVERSTATED["irrrlMortgagePaymentChange"]
        )
        self.assertGreater(OVERSTATED["irrrlMortgagePaymentChange"], 0)


# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# The first-year figure, against the real engine.
#
# Rebuilt on ISA-07 (Salvador, PR #490, 2026-10-21): this branch's own escrow
# normalisation is gone, and the like-for-like mortgage comparison is main's
# irrrlMortgagePaymentChange -- current_housing_payment less the new payment,
# escrow on BOTH sides rather than stripped from both.
# --------------------------------------------------------------------------
CLIENT_LEVEL = 50


def _irrrl_engine(**kwargs):
    """The real engine over the shared FHA file, as a level-2 client."""
    from sales_app.services import UserFinancialStatus
    from sales_app.tests.test_fha_loan_amount import _fha_data
    from sales_app.tests.test_home_equity_loan import _mocked_db

    data = _fha_data()
    data[CLIENT_LEVEL] = 2
    with _mocked_db():
        return UserFinancialStatus(data, **kwargs)


class TheFirstYearFigureIsBuiltOnTheMortgageLegTests(SimpleTestCase):
    """The card says "payment savings + liquidity", so the savings half has
    to be the mortgage payment -- not the total reduction, which adds the
    debts the skipped-payment cash clears. Every round of this review turned
    on comparing like with like.
    """

    def test_it_is_a_year_of_the_mortgage_change_plus_the_closing_cash(self):
        u = _irrrl_engine()
        self.assertIsNotNone(u.irrrl_mortgage_payment_change)
        self.assertAlmostEqual(
            u.first_year_financial_impact_irrrl,
            u.irrrl_mortgage_payment_change * 12
            + u.cash_benefit_deferred_payment_5escrows,
            places=2,
        )

    def test_the_mortgage_leg_is_ISA_07s_own_figure(self):
        """Not a second definition of the same comparison."""
        u = _irrrl_engine()
        self.assertAlmostEqual(
            u.irrrl_mortgage_payment_change,
            u.current_housing_payment - u.total_new_payment_with_escrow,
            places=2,
        )

    def test_it_does_not_quietly_use_the_debt_leg_as_well(self):
        """irrrlPaymentEliminated belongs to the total reduction, not here."""
        u = _irrrl_engine()
        eliminated = (u.irrrl_payoff or {}).get("payment_eliminated") or 0
        if eliminated:
            self.assertNotAlmostEqual(
                u.first_year_financial_impact_irrrl,
                (u.irrrl_mortgage_payment_change + eliminated) * 12
                + u.cash_benefit_deferred_payment_5escrows,
                places=2,
            )

    def test_every_other_product_gets_nothing(self):
        """None, not zero, for a client this figure does not describe."""
        from sales_app.services import UserFinancialStatus
        from sales_app.tests.test_fha_loan_amount import _fha_data
        from sales_app.tests.test_home_equity_loan import _mocked_db

        for level in (1, 3, 5, 8):
            with self.subTest(level=level):
                data = _fha_data()
                data[CLIENT_LEVEL] = level
                with _mocked_db():
                    u = UserFinancialStatus(data)
                self.assertIsNone(u.first_year_financial_impact_irrrl)
                self.assertIsNone(u.irrrl_mortgage_payment_change)
