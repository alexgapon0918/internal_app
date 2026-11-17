"""Blank quote inputs render "Unavailable" and never crash (CALC-09).

Due-diligence finding, confirmed by Salvador on 2026-10-19 ("correct, but this
fix should not be crashing the pipeline"): the view builders turn every NULL
column into 0 before the engine runs, so

  * a client with no home value was sized a $0 loan on the capped products and
    the whole debt landed in "leftover" -- a $900 card showed a $10,296/mo
    leftover payment;
  * a client with no FICO was priced at the worst tier (+1.00%).

The rule pinned here: a missing home value makes the OFFER unavailable
(figures None, a reason the page can show), current-state figures are kept,
and nothing raises on the way -- not the engine, not the profile page, not the
printed documents, not the mailer export.

Salvador, 2026-10-19 (second pass): a missing FICO is NOT unavailable any
more. The quote is priced at 620 and flagged as assumed
(calculatedData.quoteAssumedInputs); see test_input_requirements for the rest.
"""

from contextlib import contextmanager
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import Users
from sales_app.services import (
    QUOTE_OFFER_KEYS,
    UserFinancialStatus,
    calculate_new_rate,
    home_equity_loan_amount,
    new_loan_amount,
    quote_unavailable_reasons,
)
from sales_app.tests.test_add_spouse_356 import make_fin, make_user
from sales_app.tests.test_fha_loan_amount import _fha_data

BASE = 0.0675
LEVELS = (1, 2, 3, 4, 5, 6, 8)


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
            ), patch(
                "sales_app.services.property_estimated_value", return_value=None
            ), patch(
                "sales_app.services.get_base_rate", return_value=BASE
            ), patch(
                "sales_app.services.get_cpi_data_for_year", return_value={}
            ):
                yield


def _quote(level=6, home_value=None, fico=None, **kwargs):
    """The engine on the standard fixture, with the given blanks.

    None means "leave the fixture's value"; pass 0 to model a NULL, which is
    what the view builders hand the engine.
    """
    data = _fha_data()
    data[50] = level
    if home_value is not None:
        data[15] = home_value
    if fico is not None:
        data[11] = fico
    with _mocked_db():
        return UserFinancialStatus(data, **kwargs).to_dict()


class SizingOnUnknownCollateralTests(SimpleTestCase):
    """The reference case from the audit: Conventional, debt $330k, home NULL."""

    def test_no_zero_dollar_loan_on_a_capped_product(self):
        loan, _cost, leftover = new_loan_amount(
            total_current_debt=330_000, mortgage_balance=250_000, level=6, home_value=0
        )
        self.assertAlmostEqual(loan, 330_000 * 1.04, places=2)
        self.assertEqual(leftover, 0)

    def test_the_pipeline_minus_one_is_unknown_too(self):
        loan, _cost, leftover = new_loan_amount(
            total_current_debt=330_000, mortgage_balance=250_000, level=6, home_value=-1
        )
        self.assertGreater(loan, 0)
        self.assertEqual(leftover, 0)

    def test_a_known_value_still_caps(self):
        loan, _cost, leftover = new_loan_amount(
            total_current_debt=330_000,
            mortgage_balance=250_000,
            level=6,
            home_value=300_000,
        )
        self.assertAlmostEqual(loan, 240_000, places=2)
        # Unfunded debt carries no 4% uplift (Salvador, 2026-10-26).
        self.assertAlmostEqual(leftover, 330_000 - 240_000 / 1.04, places=2)

    def test_home_equity_loan_on_unknown_collateral(self):
        loan, _cost, leftover = home_equity_loan_amount(
            payoff=50_000, first_mortgage_balance=200_000, home_value=0, max_cltv=0.8
        )
        self.assertAlmostEqual(loan, 53_000, places=2)
        self.assertEqual(leftover, 0.0)


class PricingOnUnknownFicoTests(SimpleTestCase):
    def test_unknown_fico_is_not_the_worst_tier(self):
        for fico in (0, None, -1):
            with self.subTest(fico=fico):
                self.assertAlmostEqual(
                    calculate_new_rate(
                        ltv=0.5,
                        loan_amount=200_000,
                        fico_score=fico,
                        today_base_rate=BASE,
                    ),
                    BASE,
                )

    # The FICO tiers now come from the rate sheets (Salvador, 2026-10-14). One
    # VA sheet, par 6.750: under 600 costs 2 points (first rung at par 7.250,
    # +0.500), 600-639 costs 1 point (7.000, +0.250).
    _FICO_SHEET = {
        "lender": "Test",
        "effective": "2026-10-14T08:00:00-04:00",
        "products": {
            "va_30": [["6.750", "100.000"], ["7.000", "101.000"], ["7.250", "102.000"]]
        },
        "adjustments": [
            {"name": "<600", "value": "-2.000", "when": {"fico": [None, 599]}},
            {"name": "600-639", "value": "-1.000", "when": {"fico": [600, 639]}},
        ],
    }

    def _va(self, fico):
        with patch(
            "sales_app.rate_sheets.pricer.load_sheets", return_value=(self._FICO_SHEET,)
        ):
            return calculate_new_rate(
                ltv=0.5,
                loan_amount=200_000,
                fico_score=fico,
                today_base_rate=BASE,
                family="va",
            )

    def test_a_real_low_score_still_pays_the_tier(self):
        self.assertAlmostEqual(self._va(580), BASE + 0.005)
        # No sheet for the product: the base rate, low score or not.
        self.assertAlmostEqual(
            calculate_new_rate(
                ltv=0.5, loan_amount=200_000, fico_score=580, today_base_rate=BASE
            ),
            BASE,
        )

    def test_an_unknown_score_prices_at_the_assumed_620_not_the_worst_tier(self):
        for fico in (0, None, -1):
            with self.subTest(fico=fico):
                self.assertAlmostEqual(self._va(fico), BASE + 0.0025)


class ReasonsTests(SimpleTestCase):
    def test_reasons(self):
        self.assertEqual(quote_unavailable_reasons(400_000, 700), [])
        self.assertEqual(quote_unavailable_reasons(0, 700), ["homeMarketValue"])
        self.assertEqual(quote_unavailable_reasons(-1, 700), ["homeMarketValue"])
        self.assertEqual(
            quote_unavailable_reasons(None, None), ["homeMarketValue", "fico"]
        )

    def test_a_quoted_rate_waives_fico_but_not_home_value(self):
        self.assertEqual(quote_unavailable_reasons(400_000, 0, quoted_rate=6.5), [])
        self.assertEqual(
            quote_unavailable_reasons(0, 0, quoted_rate=6.5), ["homeMarketValue"]
        )


class EngineOutputTests(SimpleTestCase):
    def test_known_inputs_are_available_and_unchanged(self):
        out = _quote()
        calc = out["calculatedData"]
        self.assertIs(calc["quoteAvailable"], True)
        self.assertEqual(calc["quoteUnavailableReasons"], [])
        self.assertIsNotNone(calc["newLoanAmountGoodLoan"])
        self.assertIsNotNone(calc["totalMonthlySavingsWithTaxes"])
        self.assertGreater(out["financialData"]["homeMarketValue"], 0)

    def test_missing_home_value_blanks_the_offer_not_the_current_state(self):
        known = _quote()["calculatedData"]
        out = _quote(home_value=0)
        calc = out["calculatedData"]
        self.assertIs(calc["quoteAvailable"], False)
        self.assertEqual(calc["quoteUnavailableReasons"], ["Home value"])
        for key in QUOTE_OFFER_KEYS:
            if key in calc:
                self.assertIsNone(calc[key], key)
        self.assertIsNone(out["financialData"]["homeMarketValue"])
        self.assertIsNone(calc["totalAvailableEquity"])
        # What the client owes and pays today does not depend on the value.
        self.assertEqual(calc["totalMonthlyPayment"], known["totalMonthlyPayment"])
        self.assertEqual(calc["totalCurrentBalance"], known["totalCurrentBalance"])

    def test_missing_fico_prices_at_620_and_says_so(self):
        at_620 = _quote(fico=620)["calculatedData"]
        for blank in (0, -1, 9999):
            with self.subTest(fico=blank):
                out = _quote(fico=blank)
                calc = out["calculatedData"]
                self.assertIs(calc["quoteAvailable"], True)
                self.assertEqual(calc["quoteAssumedInputs"], {"fico": 620})
                self.assertAlmostEqual(
                    calc["newRateGoodLoan"], at_620["newRateGoodLoan"]
                )
                # 620 is a pricing stand-in, never the client's score.
                self.assertIsNone(out["userData"]["fico"])
                self.assertIsNone(calc["ficoScoreSkyrocket"])

    def test_a_real_fico_is_not_assumed(self):
        self.assertEqual(_quote(fico=700)["calculatedData"]["quoteAssumedInputs"], {})

    def test_a_rep_quoted_rate_keeps_a_no_fico_offer(self):
        calc = _quote(fico=0, quoted_rate=6.5)["calculatedData"]
        self.assertIs(calc["quoteAvailable"], True)
        self.assertAlmostEqual(calc["newRateGoodLoan"], 0.065)

    def test_no_level_crashes_on_blank_inputs(self):
        """The no-crash half of the rule, on every product."""
        for level in LEVELS:
            for home, fico in ((0, None), (None, 0), (0, 0), (-1, 0)):
                with self.subTest(level=level, home=home, fico=fico):
                    calc = _quote(level=level, home_value=home, fico=fico)[
                        "calculatedData"
                    ]
                    # Only the home value makes it unavailable; FICO is assumed.
                    self.assertIs(calc["quoteAvailable"], home is None)

    def test_no_fake_leftover_reaches_the_engine_state(self):
        """Before: home NULL on Conventional gave a $0 loan and the whole debt
        as leftover. The engine's own figures are now sized on the debt."""
        data = _fha_data()
        data[50] = 6
        data[15] = 0
        with _mocked_db():
            ufs = UserFinancialStatus(data)
        self.assertGreater(ufs.new_loan_amount, 0)
        self.assertEqual(float(ufs.leftover_debt or 0), 0.0)


@override_settings(SECURE_SSL_REDIRECT=False)
class PagesRenderUnavailableTests(TestCase):
    """The profile and the printed documents render a blank-input client."""

    databases = ["default", "for_auth"]

    def setUp(self):
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)
        self.rep = get_user_model().objects.create_user(
            username="blankrep", password="pw12345!"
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
        # The profile pulls a title record on open; never call the vendor here.
        pull = patch("sales_app.completeness.store.fetch_and_store")
        pull.start()
        self.addCleanup(pull.stop)

        self.blank = make_user("Blank", "Inputs")
        make_fin(
            self.blank,
            level=6,
            home_market_value=None,
            purchase_price=None,
            resolving_debt=Decimal("900"),
            resolving_debt_monthly_payment=Decimal("28"),
        )
        Users.objects.filter(pk=self.blank.pk).update(fico=None)

    def test_profile_says_unavailable(self):
        response = self.client.get(reverse("user_detail", args=[self.blank.user_id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Unavailable")
        self.assertContains(response, "Home value")
        # No FICO: priced at 620, flagged on the profile and in the checklist.
        self.assertContains(response, 'id="ficoValue">620 <span')
        self.assertContains(response, "Assumed")

    def test_printed_documents_say_what_to_add_instead_of_crashing(self):
        """Before: a $0 loan printed as an offer; with the figures blanked, the
        book builders would have divided None (a 500). Now: a 409 page that
        names the missing input, and no document with blank amounts."""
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
                response = self.client.get(reverse(name, args=[self.blank.user_id]))
                self.assertEqual(response.status_code, 409)
                self.assertContains(response, "Home value", status_code=409)
                self.assertContains(response, "can't be created yet", status_code=409)
                self.assertNotContains(response, "FICO score", status_code=409)

    def test_a_complete_file_still_prints(self):
        full = make_user("Full", "Inputs", fico=720, birth_date="197001")
        make_fin(full, level=6)
        response = self.client.get(reverse("generate_one_pagers", args=[full.user_id]))
        self.assertEqual(response.status_code, 200)

    def test_financial_data_reports_why(self):
        from sales_app.views import get_user_financial_data

        calc = get_user_financial_data(self.blank.user_id)["calculated_data"][
            "calculatedData"
        ]
        self.assertIs(calc["quoteAvailable"], False)
        self.assertEqual(calc["quoteUnavailableReasons"], ["Home value"])
        self.assertEqual(calc["quoteAssumedInputs"], {"fico": 620})
        self.assertIsNone(calc["totalMonthlySavingsWithTaxes"])
        self.assertIsNone(calc["leftoverPayment"])
