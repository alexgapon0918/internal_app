"""ISA-07 -- an IRRRL is offered only when it passes VA's net tangible benefit test.

Salvador, 2026-10-19: "Gate per VA Guideline". The rules, from 38 U.S.C. 3709
as VA Circular 26-19-22 applies it (38 CFR 36.4307 has not been amended to
carry the statute; see the block comment above irrrl_net_tangible_benefit):

- rate:        the new rate at least 0.50 points under the old one, fixed to
               fixed; 2.00 into an ARM (3709(b)(2)-(3)).
- recoupment:  recoupable costs / monthly P&I drop within 36 months
               (3709(a); Circular 3.a(3)). No P&I drop and any such cost is a
               failure (Circular 3.a(1)(b); 38 CFR 36.4307(a)(3)).
- seasoning:   210 days from the first payment due date of the loan being
               refinanced (3709(c)); six payments made cannot be checked.

A failing IRRRL is not an offer: the rep sees the reasons and figures, every
document raises IrrrlNotOffered (a 409 page), and the mailer exports skip the
client. Other levels are untouched.
"""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.middleware import IrrrlNotOfferedMiddleware
from sales_app.services import (
    IRRRL_NTB_MIN_RATE_DROP_FIXED,
    IRRRL_RECOUPMENT_MAX_MONTHS,
    IRRRL_SEASONING_DAYS,
    IrrrlNotOffered,
    UserFinancialStatus,
    irrrl_first_payment_due,
    irrrl_net_tangible_benefit,
    irrrl_ntb_failure,
    raise_if_irrrl_not_offered,
)
from sales_app.tests.test_add_spouse_356 import make_fin, make_user
from sales_app.tests.test_irrrl_skipped_payment_payoff import _irrrl

TODAY = date(2026, 10, 19)


def ntb(**overrides):
    """A clean pass unless overridden: 7.00% to 6.00%, P&I $2,000 to $1,700,
    $7,125 of costs (23.75 months), loan closed in 2018."""
    kwargs = dict(
        current_rate_pct=7.0,
        new_rate_pct=6.0,
        current_pi=2000.0,
        new_pi=1700.0,
        recoupable_costs=7125.0,
        loan_date="2018-01-15",
        as_of=TODAY,
    )
    kwargs.update(overrides)
    return irrrl_net_tangible_benefit(**kwargs)


class TheRateTestTests(SimpleTestCase):
    def test_the_thresholds_are_the_statutes(self):
        self.assertEqual(IRRRL_NTB_MIN_RATE_DROP_FIXED, 0.50)
        self.assertEqual(IRRRL_RECOUPMENT_MAX_MONTHS, 36)
        self.assertEqual(IRRRL_SEASONING_DAYS, 210)

    def test_exactly_half_a_point_passes(self):
        """'not less than 50 basis points less' -- 50 is enough. 7.00 - 6.50
        in floats is 0.4999999; the test must not fail on that."""
        result = ntb(current_rate_pct=7.0, new_rate_pct=6.5)
        self.assertEqual(result["rateDrop"], 0.5)
        self.assertNotIn("rate", result["failureCodes"])

    def test_less_than_half_a_point_fails_with_the_figures(self):
        result = ntb(current_rate_pct=6.875, new_rate_pct=6.5)
        self.assertFalse(result["passes"])
        self.assertIn("rate", result["failureCodes"])
        self.assertIn(
            "Rate drops 0.375 points (6.875% to 6.500%)", result["reasons"][0]
        )
        self.assertIn("VA requires a drop of at least 0.500", result["reasons"][0])
        self.assertIn("3709(b)(2)", result["reasons"][0])

    def test_a_higher_rate_fails(self):
        """The audit's IRRRL tag: median current rate about 3%, quoted 6%+."""
        result = ntb(current_rate_pct=3.0, new_rate_pct=6.25)
        self.assertIn("rate", result["failureCodes"])
        self.assertEqual(result["rateDrop"], -3.25)
        self.assertIn(
            "Rate goes up 3.250 points (3.000% to 6.250%)", result["reasons"][0]
        )

    def test_into_an_adjustable_rate_needs_two_points(self):
        self.assertIn(
            "rate", ntb(new_rate_pct=5.5, new_loan_is_arm=True)["failureCodes"]
        )
        result = ntb(new_rate_pct=5.0, new_loan_is_arm=True)
        self.assertNotIn("rate", result["failureCodes"])
        self.assertEqual(result["rateDropRequired"], 2.0)

    def test_an_estimated_rate_is_said_to_be_one(self):
        result = ntb(current_rate_estimated=True)
        self.assertTrue(
            any("current rate is an estimate" in n for n in result["unchecked"])
        )

    def test_no_rate_cannot_pass(self):
        result = ntb(current_rate_pct=None)
        self.assertIn("rate_unknown", result["failureCodes"])


class TheRecoupmentTestTests(SimpleTestCase):
    def test_costs_over_the_monthly_pi_drop(self):
        result = ntb()
        self.assertTrue(result["passes"])
        self.assertEqual(result["piReduction"], 300.0)
        self.assertEqual(result["recoupmentMonths"], 23.8)

    def test_thirty_six_months_passes_and_a_day_more_fails(self):
        self.assertTrue(ntb(recoupable_costs=300.0 * 36)["passes"])
        result = ntb(recoupable_costs=300.0 * 36 + 30)
        self.assertEqual(result["failureCodes"], ["recoupment"])
        self.assertIn(
            "take over 36 months to recoup at $300 a month", result["reasons"][0]
        )
        self.assertIn("VA allows 36 (38 U.S.C. 3709(a))", result["reasons"][0])

    def test_no_pi_drop_with_costs_fails(self):
        """Circular 26-19-22 3.a(1)(b): same or higher P&I, no costs allowed."""
        result = ntb(current_pi=1500.0, new_pi=1700.0)
        self.assertEqual(result["failureCodes"], ["pi_not_lower"])
        self.assertIsNone(result["recoupmentMonths"])
        self.assertIn("$1,500 to $1,700", result["reasons"][0])
        self.assertIn("$7,125", result["reasons"][0])

    def test_no_pi_drop_and_no_costs_passes_recoupment(self):
        result = ntb(current_pi=1500.0, new_pi=1700.0, recoupable_costs=0)
        self.assertNotIn("pi_not_lower", result["failureCodes"])

    def test_an_estimated_pi_is_said_to_be_one(self):
        result = ntb(current_pi_estimated=True)
        self.assertTrue(any("escrow estimate" in n for n in result["unchecked"]))


class TheSeasoningTestTests(SimpleTestCase):
    def test_vas_own_example(self):
        """Circular 26-19-22 3.c(2): closed March 8, 2019, first due May 1,
        seasoned November 27, 2019."""
        self.assertEqual(irrrl_first_payment_due("20190308"), date(2019, 5, 1))
        result = ntb(loan_date="2019-03-08", as_of=date(2019, 11, 26))
        self.assertEqual(result["seasonedOn"], "2019-11-27")
        self.assertEqual(result["failureCodes"], ["seasoning"])
        self.assertIn("first payment was due about May 1, 2019", result["reasons"][0])
        self.assertIn("from Nov 27, 2019", result["reasons"][0])
        self.assertTrue(ntb(loan_date="2019-03-08", as_of=date(2019, 11, 27))["passes"])

    def test_year_end_and_dayless_dates(self):
        self.assertEqual(irrrl_first_payment_due("2025-11-20"), date(2026, 1, 1))
        self.assertEqual(irrrl_first_payment_due("2025-12-03"), date(2026, 2, 1))
        self.assertEqual(irrrl_first_payment_due("20250600"), date(2025, 8, 1))
        self.assertEqual(irrrl_first_payment_due("20250615.0"), date(2025, 8, 1))
        self.assertIsNone(irrrl_first_payment_due(0))

    def test_no_or_estimated_loan_date_is_not_tested_but_said(self):
        for kwargs in ({"loan_date": None}, {"loan_date_estimated": True}):
            with self.subTest(**kwargs):
                result = ntb(**kwargs)
                self.assertTrue(result["passes"])
                self.assertIsNone(result["seasonedOn"])
                self.assertTrue(any("seasoning" in n for n in result["unchecked"]))

    def test_what_the_data_cannot_check_is_always_listed(self):
        notes = " ".join(ntb()["unchecked"])
        self.assertIn("Six consecutive payments", notes)
        self.assertIn("fixed or adjustable", notes)
        self.assertIn("3709(b)(4)", notes)


class TheEngineTests(SimpleTestCase):
    def test_a_low_rate_irrrl_fails_and_says_why(self):
        """_level2_combined_data_list: 2.80% today against 5.625%: the rate
        goes up 2.825 points and P&I goes up, with $7,125 of costs.

        5.625% = the 5.75% base + the average VA IRRRL rate-sheet LLPA for
        FICO 720, $292,125, 73% LTV: HomeXpress -0.125 (6.625 vs par 6.750),
        MLB -0.375 (6.500 vs 6.875), Newrez -0.115 (6.875 vs 6.990), PRMG
        0.000 (6.750), Rocket -0.010 (6.740 vs 6.750); mean -0.125."""
        cd = _irrrl().to_dict()["calculatedData"]
        self.assertIs(cd["irrrlNtbPasses"], False)
        self.assertEqual(cd["irrrlNtb"]["failureCodes"], ["rate", "pi_not_lower"])
        self.assertEqual(cd["irrrlNtb"]["rateDrop"], -2.825)
        self.assertEqual(cd["irrrlNtb"]["recoupableCosts"], 7125.0)
        self.assertEqual(cd["irrrlNtb"]["seasonedOn"], "2018-09-27")
        self.assertIs(irrrl_ntb_failure({"calculatedData": cd}), cd["irrrlNtb"])

    def test_a_high_rate_irrrl_passes(self):
        """7.50% to 5.625% (see above): P&I $2,097.64 to $1,690.04, $7,125 of
        costs is 17.5 months. The funding fee is financed but not counted."""
        ufs = _irrrl(i31=7.5)
        cd = ufs.to_dict()["calculatedData"]
        self.assertIs(cd["irrrlNtbPasses"], True)
        self.assertEqual(cd["irrrlNtb"]["piReduction"], 407.60)
        self.assertEqual(cd["irrrlNtb"]["recoupmentMonths"], 17.5)
        self.assertGreater(ufs.va_funding_fee, 0)
        self.assertEqual(
            cd["irrrlNtb"]["recoupableCosts"], round(ufs.estimated_closing_cost, 2)
        )
        self.assertIsNone(irrrl_ntb_failure({"calculatedData": cd}))

    def test_an_unknown_rate_is_tested_as_the_estimate_and_flagged(self):
        """-1 is resolved to the 5.75% era fallback: zero drop, and the
        notice says the rate is an estimate."""
        cd = _irrrl(i31=-1).to_dict()["calculatedData"]
        self.assertIn("rate", cd["irrrlNtb"]["failureCodes"])
        self.assertTrue(
            any("current rate is an estimate" in n for n in cd["irrrlNtb"]["unchecked"])
        )

    def test_the_pipeline_flags_say_which_inputs_are_estimates(self):
        """Step 5.8's imputed flags, passed by name. An exported row carries
        them as strings; "false" must not read as true."""
        from sales_app.tests.test_irrrl_skipped_payment_payoff import _no_db
        from sales_app.tests.test_services import _level2_combined_data_list

        def notes(**flags):
            with _no_db(0.0575):
                ufs = UserFinancialStatus(_level2_combined_data_list(), **flags)
            return " ".join(ufs.to_dict()["calculatedData"]["irrrlNtb"]["unchecked"])

        self.assertNotIn("current rate is an estimate", notes())
        self.assertNotIn(
            "current rate is an estimate", notes(mortgage_current_rate_imputed="false")
        )
        self.assertIn(
            "current rate is an estimate", notes(mortgage_current_rate_imputed=True)
        )
        self.assertIn(
            "loan date is an estimate", notes(original_loan_date_imputed="true")
        )
        self.assertNotIn(
            "loan date is an estimate", notes(original_loan_date_imputed=False)
        )

    def test_other_levels_are_not_tested(self):
        for level in (1, 3, 5, 6, 8):
            with self.subTest(level=level):
                cd = _irrrl(i50=level).to_dict()["calculatedData"]
                self.assertIsNone(cd["irrrlNtb"])
                self.assertIsNone(cd["irrrlNtbPasses"])
                self.assertIsNone(irrrl_ntb_failure({"calculatedData": cd}))


class TheBlockTests(SimpleTestCase):
    def _failing(self):
        return {
            "calculatedData": {
                "irrrlNtb": ntb(current_rate_pct=3.0),
                "irrrlNtbPasses": False,
            }
        }

    def test_raise_carries_the_reasons(self):
        with self.assertRaises(IrrrlNotOffered) as caught:
            raise_if_irrrl_not_offered(self._failing(), 42)
        self.assertEqual(caught.exception.user_id, 42)
        self.assertIn("Rate goes up 3.000 points", caught.exception.reasons[0])

    def test_a_pass_or_another_product_does_not_raise(self):
        raise_if_irrrl_not_offered({"calculatedData": {"irrrlNtb": ntb()}}, 1)
        raise_if_irrrl_not_offered({"calculatedData": {"irrrlNtb": None}}, 1)
        raise_if_irrrl_not_offered({}, 1)
        raise_if_irrrl_not_offered(None, 1)

    def test_the_middleware_renders_a_409_with_the_reasons(self):
        mw = IrrrlNotOfferedMiddleware(lambda request: None)
        request = RequestFactory().get("/")
        exc = IrrrlNotOffered(42, self._failing()["calculatedData"]["irrrlNtb"])
        with patch("sales_app.middleware.render") as render:
            render.return_value = "page"
            self.assertEqual(mw.process_exception(request, exc), "page")
        args, kwargs = render.call_args
        self.assertEqual(args[1], "irrrl_not_offered.html")
        self.assertEqual(kwargs["status"], 409)
        self.assertEqual(args[2]["user_id"], 42)
        self.assertIsNone(mw.process_exception(request, ValueError("x")))

    def test_the_book_builder_refuses(self):
        """Every book, letter, one-pager, rebuttal and envelope goes through
        prepare_book_context, including the bulk generators."""
        from sales_app.utils.pdf_utils import prepare_book_context

        failing = self._failing()
        with self.assertRaises(IrrrlNotOffered):
            prepare_book_context(7, lambda user_id: {"calculated_data": failing})

    def test_the_notice_names_the_test_and_the_figures(self):
        html = render_to_string(
            "partials/irrrl_ntb_notice.html",
            {
                "irrrl_ntb": ntb(
                    current_rate_pct=6.75, new_rate_pct=6.5, recoupable_costs=20000
                )
            },
        )
        self.assertIn("Does not meet VA's IRRRL net tangible benefit test", html)
        self.assertIn("Rate drops 0.250 points (6.750% to 6.500%)", html)
        self.assertIn("Rate drop: 0.250 points (VA minimum 0.500)", html)
        self.assertIn("Recoupment: 67 months (VA maximum 36)", html)
        self.assertIn("Not an offer.", html)

    def test_a_pass_shows_only_when_asked(self):
        self.assertNotIn(
            "Meets",
            render_to_string("partials/irrrl_ntb_notice.html", {"irrrl_ntb": ntb()}),
        )
        html = render_to_string(
            "partials/irrrl_ntb_notice.html", {"irrrl_ntb": ntb(), "show_pass": True}
        )
        self.assertIn("Meets VA's IRRRL net tangible benefit test", html)
        self.assertEqual(
            render_to_string(
                "partials/irrrl_ntb_notice.html", {"irrrl_ntb": None}
            ).strip(),
            "",
        )


@override_settings(SECURE_SSL_REDIRECT=False)
class TheRepSeesItAndNothingPrintsTests(TestCase):
    """Through the real views: the profile says why; documents are a 409."""

    databases = ["default", "for_auth"]

    def setUp(self):
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)
        self.rep = get_user_model().objects.create_user(
            username="ntbrep", password="pw12345!"
        )
        device = TOTPDevice.objects.create(
            user=self.rep, name="default", confirmed=True
        )
        otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        otp_patch.start()
        self.addCleanup(otp_patch.stop)
        self.client.force_login(self.rep)
        pull = patch("sales_app.completeness.store.fetch_and_store")
        pull.start()
        self.addCleanup(pull.stop)

        # 3.00% today: no IRRRL at today's rates beats that by half a point.
        self.failing = make_user("Low", "Rate", fico=740)
        make_fin(
            self.failing,
            level=2,
            mortgage_current_rate=Decimal("3.00"),
            mortgage_highest_balance=Decimal("302302"),
            original_loan_amount=Decimal("330000"),
        )

    def test_the_profile_says_why(self):
        response = self.client.get(reverse("user_detail", args=[self.failing.user_id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, "Does not meet VA's IRRRL net tangible benefit test"
        )
        self.assertContains(response, "IRRRL not offered (fails VA test)")
        self.assertContains(response, "3709(b)(2)")

    def test_no_document_presents_the_irrrl(self):
        for name in (
            "generate_pdf",
            "generate_pdf_book",
            "generate_one_pagers",
            "generate_rebuttals",
            "generate_second_letter",
            "generate_email",
            "generate_book_email",
        ):
            with self.subTest(view=name):
                response = self.client.get(reverse(name, args=[self.failing.user_id]))
                self.assertEqual(response.status_code, 409)
                self.assertContains(
                    response, "No IRRRL document for this client", status_code=409
                )
                self.assertContains(
                    response, "VA requires a drop of at least 0.500", status_code=409
                )

    def test_the_mailer_export_leaves_the_client_out(self):
        from sales_app.management.commands.prep_bonzo import process_one_user

        self.assertIsNone(process_one_user(str(self.failing.user_id)))

    def test_a_non_irrrl_client_at_the_same_rate_still_prints(self):
        # A birth date: the one-pagers print the client's age, and CALC-09
        # (#533) refuses them without one.
        other = make_user("Same", "Rate", fico=740, birth_date="198001")
        make_fin(other, level=6, mortgage_current_rate=Decimal("3.00"))
        response = self.client.get(reverse("generate_one_pagers", args=[other.user_id]))
        self.assertEqual(response.status_code, 200)
