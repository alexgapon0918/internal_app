"""sales_app/figures.py: one rounding rule, one display dict, every surface.

Salvador, 2026-10-21: rates and APR to 3 decimals, dollars whole (half up),
months and years whole -- rounded once, in one place.

The fixture is client 365707 (test_one_quote_debt_rule / test_ssp_figures_396)
through the real engine: $7,007/mo today, $2,875.20/mo saved, 238 months left.
"""

import re
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.template.loader import render_to_string
from django.test import SimpleTestCase

from sales_app import figures, views
from sales_app.client_types import LEVEL_FHA
from sales_app.tests.test_one_quote_debt_rule import (
    USER_ID,
    _Blank,
    _client,
    _email_context,
    _printed,
)
from sales_app.utils.pdf_utils import prepare_book_context


class RoundingRuleTests(SimpleTestCase):
    def test_dollars_are_whole_and_half_up(self):
        self.assertEqual(figures.money(2746.5), 2747)  # round() would say 2746
        self.assertEqual(figures.money(2746.49), 2746)
        self.assertEqual(figures.money(0.5), 1)
        self.assertEqual(figures.money(-268.5), -269)  # away from zero
        self.assertEqual(figures.money("1,946.50"), 1947)
        self.assertEqual(figures.money(Decimal("1.5")), 2)

    def test_rates_are_three_decimals_half_up(self):
        self.assertEqual(figures.rate(0.071245), Decimal("7.125"))
        self.assertEqual(figures.rate(0.0712449), Decimal("7.124"))
        self.assertEqual(str(figures.rate(0.0675)), "6.750")
        self.assertEqual(str(figures.rate_from_percent(7.78)), "7.780")
        self.assertEqual(str(figures.rate_from_percent(6.8745)), "6.875")

    def test_terms_are_whole(self):
        self.assertEqual(figures.years(138), 12)  # 11.5 years, half up
        self.assertEqual(figures.years(137), 11)
        self.assertEqual(figures.whole(11.833), 12)

    def test_shares_and_dti_are_whole(self):
        self.assertEqual(str(figures.percent(71.25)), "71")
        self.assertEqual(str(figures.percent(71.5)), "72")  # half up
        self.assertEqual(str(figures.percent(20)), "20")

    def test_compact(self):
        self.assertEqual(figures.compact(512.4), "$512")
        self.assertEqual(figures.compact(999.5), "$1K")
        self.assertEqual(figures.compact(35_499.4), "$35K")
        self.assertEqual(figures.compact(35_500), "$36K")
        self.assertEqual(figures.compact(1_000_000), "$1M")
        self.assertEqual(figures.compact(1_040_000), "$1.04M")
        self.assertEqual(figures.compact(1_234_567), "$1.23M")
        self.assertEqual(figures.compact(-35_400), "-$35K")

    def test_compact_sums_add_up_in_thousands(self):
        # $219K + $729K prints $948K, not compact(947,999) = $948K by luck.
        self.assertEqual(figures.compact_sum(218_600, 728_737), "$948K")
        self.assertEqual(figures.compact_sum(1_400, 1_400), "$2K")  # 1K + 1K
        self.assertEqual(figures.compact_sum(400_000, 800_000), "$1.2M")

    def test_blanks_stay_blank(self):
        for fn in (figures.money, figures.rate, figures.years, figures.compact):
            for blank in (None, "", "abc", True, float("nan")):
                with self.subTest(fn=fn.__name__, blank=blank):
                    self.assertIsNone(fn(blank))


def _result():
    with _client():
        return views.get_user_financial_data(USER_ID)["calculated_data"]


class NewEngineKeysTests(SimpleTestCase):
    """Each new key against the fixture's own figures, by hand."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.calc = _result()["calculatedData"]

    def assertKey(self, key, expected, places=4):
        value = self.calc[key]
        if expected is None:
            self.assertIsNone(value, key)
        else:
            self.assertAlmostEqual(value, expected, places=places, msg=key)

    def test_interest_and_totals(self):
        saved = 728_737.4221117748 - 103_716.92980912635
        self.assertKey("interestSavingsWithGoodLoan", saved)
        self.assertKey("lifetimeInterestSaved", saved)
        self.assertKey("totalPaidCurrentPlan", 430_600 + 728_737.4221117748)
        self.assertKey("totalPaidWithGoodLoan", 390_000 + 103_716.92980912635)
        self.assertKey("currentYearlyMortgageInterest", 212_000 * 7.78 / 100)

    def test_rates(self):
        self.assertKey("effectiveRateWithGoodLoanRaw", 0.01635, places=10)
        self.assertKey("effectiveRateReduction", 0.10864 - 0.01635, places=10)
        # The page string is 3 decimals now (it was "1.64%").
        self.assertEqual(self.calc["effectiveRateWithGoodLoan"], "1.635%")

    def test_equity(self):
        current, goodloan = 890.7563025210084, 4148.936170212766
        self.assertKey("yearlyHomeEquityCurrently", current * 12)
        self.assertKey("monthlyHomeEquityIncrease", goodloan - current)
        self.assertKey("yearlyHomeEquityIncrease", (goodloan - current) * 12)
        self.assertKey(
            "equityBuiltWithGoodLoan", 1273.7332518757048 + 2875.2029183370614
        )
        self.assertKey(
            "yearlyEquityBuiltWithGoodLoan",
            (1273.7332518757048 + 2875.2029183370614) * 12,
        )
        self.assertKey("monthlyPaymentNotToEquityCurrently", 7007 - current)
        self.assertKey("monthlyPaymentNotToEquityGoodloan", 7007 - goodloan)
        self.assertKey("homeValueIncrease", None)  # no purchase price on file

    def test_payments(self):
        self.assertKey(
            "acceleratedMonthlyPayment", 2401.2970816629386 + 2875.2029183370614
        )
        self.assertKey("installmentMonthlyPayment", 1104)  # max(1104, 0)
        self.assertKey("autoLoanTotalMonthlyPayment", 1400)  # 1400 + 0
        self.assertKey("deferredPaymentPerMonth", 4024 / 2)

    def test_irrrl_cash(self):
        net = 7351.75 - 15_000
        self.assertKey("irrrlCashAtClosingNetOfCosts", net)
        self.assertKey("irrrlFirstYearImpact", 2875.2029183370614 * 12 + net)

    def test_payment_shares(self):
        self.assertKey("mortgagePaymentShare", 2012 / 7007 * 100)
        self.assertKey("autoLoanPaymentShare", 1400 / 7007 * 100)
        self.assertKey("installmentPaymentShare", 1104 / 7007 * 100)

    def test_interest_saved_with_the_extra_300(self):
        """$390,000 at 6.25% over 360 months: interest with the reinvested
        $2,875.20 alone, less interest with a further $300 a month."""

        def interest(extra):
            rate = 0.0625 / 12
            balance, total = 390_000.0, 0.0
            payment = 390_000 * rate / (1 - (1 + rate) ** -360)
            while balance > 1e-6:
                owed = balance * rate
                total += owed
                balance -= min(payment + extra - owed, balance)
            return total

        savings = 2875.2029183370614
        expected = interest(savings) - interest(savings + 300)
        self.assertAlmostEqual(
            self.calc["interestSavedWithExtraPayment"], expected, places=1
        )


class DisplayTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.display = _result()["display"]

    def test_figures_are_rounded_by_kind(self):
        d = self.display
        self.assertEqual(d["totalMonthlyPayment"], 7007)
        self.assertEqual(d["totalMonthlySavingsWithTaxes"], 2875)
        self.assertEqual(str(d["newRateGoodLoan"]), "6.250")
        self.assertEqual(str(d["estimatedAPR"]), "6.641")
        self.assertEqual(str(d["mortgageCurrentRate"]), "7.780")
        self.assertEqual(d["effectiveRateWithGoodLoan"], "1.635%")
        self.assertEqual(d["years"]["remainingTermCurrentMortgage"], 20)
        self.assertEqual(d["years"]["termGoodLoanSavingsApplied"], 8)
        self.assertEqual(d["compact"]["homeMarketValue"], "$425K")
        self.assertEqual(d["raw"]["totalMonthlySavingsWithTaxes"], 2875.2029183370614)

    def test_sums_and_differences_use_the_printed_terms(self):
        d = self.display
        self.assertEqual(
            d["termReductionWithSavingsAppliedToRemainingTerm"],
            d["years"]["remainingTermCurrentMortgage"]
            - d["years"]["termGoodLoanSavingsApplied"],
        )
        self.assertEqual(
            d["interestSavingsWithGoodLoan"],
            d["totalInterestToBePaid"] - d["interestWithGoodLoanSavingsApplied"],
        )
        self.assertEqual(
            d["equityBuiltWithGoodLoan"],
            d["monthlyHomeEquityGoodloanNoSavings"] + d["totalMonthlySavingsWithTaxes"],
        )
        self.assertEqual(d["yearlyEquityBuiltWithGoodLoan"], 12 * 4149)
        self.assertEqual(d["effectiveRateReduction"], Decimal("9.229"))

    def test_a_blank_prints_blank_not_none(self):
        self.assertEqual(self.display["homeValueIncrease"], "")
        self.assertEqual(self.display["fhaMonthlyMip"], "")


def _portal(calculated_data):
    return render_to_string(
        "user_detail.html",
        {
            "user": _Blank(user_id=USER_ID, first_name="SAMPLE", last_name="CLIENT"),
            "client_level": LEVEL_FHA,
            "calculated_data": calculated_data,
            "provenance": {},
        },
    )


def _surface(surface, template):
    context = prepare_book_context(
        USER_ID, views.get_user_financial_data, surface=surface
    )
    context.update(client_level=LEVEL_FHA, qr_image_base64="", current_age=56)
    return render_to_string(template, context)


def _text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


class EverySurfacePrintsTheSameFigureTests(SimpleTestCase):
    """$2,875.20 a month saved prints as $2,875 everywhere; 238 months left as
    20 years; the effective rate as 1.635%."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with _client():
            calculated_data = views.get_user_financial_data(USER_ID)["calculated_data"]
            email = _email_context()
            cls.pages = {
                "portal": _portal(calculated_data),
                "book": _printed("book")[1],
                "short book": _printed("short_book")[1],
                "rebuttals": _printed("rebuttals")[1],
                "letter": _surface("letters", "second_letter.html"),
                "one-pager": _surface("one_pagers", "one_pagers.html"),
                "email": render_to_string("email_template.html", email),
            }

    def test_the_monthly_saving(self):
        for name, html in self.pages.items():
            with self.subTest(surface=name):
                text = _text(html)
                self.assertIn("$2,875", text)
                self.assertNotIn("2,875.20", text)
                self.assertNotIn("$2,874 ", text)

    def test_the_current_payment(self):
        for name, html in self.pages.items():
            if name in ("email", "letter"):
                continue  # neither quotes today's total
            with self.subTest(surface=name):
                self.assertIn("$7,007", _text(html))

    def test_the_effective_rate(self):
        for name in ("book", "short book", "email", "one-pager"):
            with self.subTest(surface=name):
                text = _text(self.pages[name])
                self.assertIn("1.635%", text)
                self.assertNotIn("1.64%", text)

    def test_no_surface_prints_cents(self):
        for name, html in self.pages.items():
            with self.subTest(surface=name):
                cents = re.findall(r"\$\d{1,3}(?:,\d{3})*\.\d{2}\b", _text(html))
                self.assertEqual(cents, [], name)


class ParityFixesTests(SimpleTestCase):
    """Cross-surface disagreements the parity check (PR #572) found."""

    def test_the_email_saves_the_headline_figure(self):
        with _client():
            html = render_to_string("email_template.html", _email_context())
        self.assertIn(
            '<strong>over <span data-figure="monthly_savings">$2,875</span> per month',
            html,
        )

    def test_no_saving_no_save_over_sentence(self):
        with _client():
            context = _email_context()
        context["calculated_data"]["calculatedData"][
            "totalMonthlySavingsWithTaxes"
        ] = -150
        figures.with_display(context["calculated_data"])
        html = render_to_string("email_template.html", context)
        self.assertNotIn("on track to save", html)
        self.assertIn("it looks like this plan can give you tax benefits", html)

    def test_the_book_says_the_payoff_term_and_the_years_sooner(self):
        """The scenario page (flagScenario2) printed years SAVED as the term."""
        source = (Path(settings.BASE_DIR) / "templates" / "pdf_book.html").read_text()
        self.assertIn(
            'become debt-free in <span data-figure="goodloan_term_years">'
            "{{ calculated_data.display.years.termGoodLoanSavingsApplied|intcomma }}"
            "</span> years{% if calculated_data.display.show."
            "termReductionWithSavingsAppliedToRemainingTerm %}, "
            '<span data-figure="years_saved">'
            "{{ calculated_data.display.termReductionWithSavingsAppliedToRemainingTerm"
            "|intcomma }}</span> years sooner{% endif %}",
            source,
        )

    def test_interest_saved_has_one_meaning_per_label(self):
        with _client():
            book = _printed("book")[1]
        self.assertIn("in total interest", book)
        self.assertNotIn("Total Interest Eliminated", book)
        irrrl = (Path(settings.BASE_DIR) / "templates" / "pdf_irrrl.html").read_text()
        self.assertIn("Mortgage Interest Saved", irrrl)
        self.assertIn("display.mortgageInterestSavedWithGoodLoan", irrrl)
        self.assertNotIn("Total Interest Eliminated", irrrl)

    def test_mortgage_interest_saved_is_its_own_key(self):
        calc = _result()["calculatedData"]
        self.assertAlmostEqual(
            calc["mortgageInterestSavedWithGoodLoan"],
            336_348.86567024176 - 103_716.92980912635,
            places=4,
        )


class HelpersForOtherSurfacesTests(SimpleTestCase):
    def test_soft_pull_figures_are_the_engine_totals_as_printed(self):
        display = _result()["display"]
        self.assertEqual(
            figures.soft_pull_figures(display),
            {
                "non_mortgage_balance": "218,600",
                "non_mortgage_payment": "4,995",
                "current_total_balance": "430,600",
                "current_total_payment": "7,007",
                "dti_before": "35",
            },
        )

    def test_json_display_is_json_safe_and_has_no_raw(self):
        import json

        shipped = figures.json_display(_result()["display"])
        decoded = json.loads(json.dumps(shipped))
        self.assertNotIn("raw", decoded)
        self.assertEqual(decoded["newRateGoodLoan"], "6.250")
        self.assertEqual(decoded["totalMonthlySavingsWithTaxes"], 2875)
        self.assertEqual(decoded["years"]["termGoodLoanSavingsApplied"], 8)


class CrmExportIsRawTests(SimpleTestCase):
    """prep_bonzo: the CRM formats, so nothing leaves already formatted."""

    def test_no_engine_value_is_a_formatted_string(self):
        from unittest.mock import MagicMock, patch

        from sales_app.management.commands import prep_bonzo

        no_blockers = MagicMock()
        no_blockers.blockers_for.return_value = []
        with _client(), patch.object(
            prep_bonzo, "report_for_context", return_value=no_blockers
        ), patch.object(
            prep_bonzo,
            "generate_credentials",
            return_value={"username_database": "x", "has_cognito_account": True},
        ):
            row = prep_bonzo.process_one_user(str(USER_ID))
        formatted = {
            key: value
            for key, value in row.items()
            if key.startswith("calculated_data_")
            and isinstance(value, str)
            and re.search(r"[%$]|\d,\d", value)
        }
        self.assertEqual(formatted, {})
        self.assertNotIn("calculated_data_display_totalMonthlyPayment", row)
        self.assertAlmostEqual(
            row["calculated_data_calculatedData_effectiveRateWithGoodLoan"], 0.01635
        )
        self.assertAlmostEqual(
            row["calculated_data_calculatedData_currentBlendedRate"], 0.10864
        )


def _losing_result():
    """365707 re-priced so nothing is a gain: the plan costs $150 a month more,
    pays off no sooner and pays more interest."""
    with _client():
        result = views.get_user_financial_data(USER_ID)
    calc = result["calculated_data"]["calculatedData"]
    calc.update(
        totalMonthlySavingsWithTaxes=-150.4,
        paymentReduction=-150.4,
        monthlyTaxSavings=0.0,
        remainingTermCurrentMortgage=90,  # 8 years, as the GoodLoan term
        termReductionWithSavingsAppliedToRemainingTerm=-0.5,
        interestWithGoodLoanSavingsApplied=900_000.0,  # more than today's
        monthlyHomeEquityGoodloanWithSavings=500.0,  # less than today's
        potentialTaxBenefitsStartingFirstYear=20_000.0,  # less than today's
    )
    calc.update(
        figures.engine_figures(calc, result["calculated_data"]["financialData"])
    )
    figures.with_display(result["calculated_data"])
    return result


class NoGainIsNotPrintedTests(SimpleTestCase):
    """2026-10-22: a sooner/saved figure that is zero or negative is hidden
    (its line, sentence or tile) on every surface; everything else shows."""

    HOOKS = ("monthly_savings", "years_saved", "interest_saved", "payment_reduction")

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        losing = _losing_result()
        cls.show = losing["calculated_data"]["display"]["show"]

        def same(_user_id):
            return losing

        cls.pages = {}
        with _client():
            for surface, template in (
                ("book", "pdf_book.html"),
                ("short_book", "pdf_short_book.html"),
                ("rebuttals", "rebuttals.html"),
                ("one_pagers", "one_pagers.html"),
                ("letters", "second_letter.html"),
                ("letters", "fourth_letter.html"),
                ("customer_pdf", "pdf.component.html"),
            ):
                context = prepare_book_context(USER_ID, same, surface=surface)
                context.update(
                    client_level=LEVEL_FHA, qr_image_base64="", current_age=56
                )
                cls.pages[template] = render_to_string(template, context)
            email = _email_context()
        email["calculated_data"] = losing["calculated_data"]
        cls.pages["email_template.html"] = render_to_string(
            "email_template.html", email
        )
        cls.pages["user_detail.html"] = _portal(losing["calculated_data"])

    def test_every_savings_figure_is_flagged_hidden(self):
        for key in (
            "totalMonthlySavingsWithTaxes",
            "paymentReduction",
            "termReductionWithSavingsAppliedToRemainingTerm",
            "interestSavingsWithGoodLoan",
            "yearlyTaxBenefitDifference",
            "monthlyHomeEquityIncrease",
        ):
            with self.subTest(key=key):
                self.assertFalse(self.show[key])

    def test_no_surface_prints_a_saving_that_is_not_one(self):
        for name, html in self.pages.items():
            for hook in self.HOOKS:
                with self.subTest(surface=name, figure=hook):
                    self.assertNotIn(f'data-figure="{hook}"', html)
            with self.subTest(surface=name, check="no negative money"):
                self.assertNotRegex(_text(html), r"\$-|-\$\d")

    def test_everything_else_still_shows(self):
        book = _text(self.pages["pdf_book.html"])
        self.assertIn("$7,007", book)  # today's payment
        self.assertIn("8 years", self.pages["pdf_book.html"].replace("</span>", ""))
        self.assertIn("$7,007", _text(self.pages["user_detail.html"]))
        self.assertIn(
            "this plan can give you tax benefits", self.pages["email_template.html"]
        )

    def test_a_gain_still_prints(self):
        with _client():
            book = _printed("book")[1]
        for hook in ("monthly_savings", "years_saved", "interest_saved"):
            with self.subTest(figure=hook):
                self.assertIn(f'data-figure="{hook}"', book)


class SmallSharesTests(SimpleTestCase):
    """2026-10-22: shares print whole; one that rounds to 0 but is not nothing
    reads "<1" and keeps its slice (geometry keeps one decimal)."""

    def test_labels(self):
        self.assertEqual(figures.share_label(0.3), "<1")
        self.assertEqual(figures.share_label(0.49), "<1")
        self.assertEqual(figures.share_label(0.5), "1")
        self.assertEqual(figures.share_label(71.5), "72")
        self.assertEqual(figures.share_label(0), "0")
        self.assertEqual(figures.share_label(None), "")

    def test_a_tiny_debt_keeps_its_share_and_reads_under_one(self):
        result = _result()
        result["calculatedData"]["autoLoanPaymentShare"] = 20 / 7007 * 100  # $20
        display = figures.with_display(result)["display"]
        self.assertEqual(display["share_text"]["autoLoanPaymentShare"], "<1")
        self.assertEqual(display["autoLoanPaymentShare"], Decimal("0.3"))
        self.assertEqual(display["share_text"]["mortgagePaymentShare"], "29")

    def test_the_chart_never_drops_a_debt(self):
        with _client():
            context = prepare_book_context(
                USER_ID, views.get_user_financial_data, surface="book"
            )
        for item in context["chart_payment"]:
            with self.subTest(label=item["label"]):
                self.assertGreater(item["pct"], 0)
                self.assertEqual(item["pct_text"], figures.share_label(item["pct"]))


class IrrrlTwoLabelsTests(SimpleTestCase):
    """2026-10-22 ruling: an IRRRL reduction is two numbers, so two labels.
    "Mortgage payment reduction" is irrrlMortgagePaymentChange, "Total monthly
    reduction" is paymentReduction; each hides on its own display.show check."""

    def _cd(self, **overrides):
        from sales_app.tests.test_second_letter_290 import OVERSTATED

        return figures.with_display({"calculatedData": {**OVERSTATED, **overrides}})

    def _hooks(self, html):
        return dict(re.findall(r'data-figure="(\w+)">([^<]*)<', html))

    def test_only_an_irrrl_quote_is_flagged(self):
        self.assertTrue(self._cd()["display"]["isIrrrl"])
        self.assertFalse(
            figures.with_display({"calculatedData": {"paymentReduction": 950.0}})[
                "display"
            ]["isIrrrl"]
        )

    def test_the_email_table_prints_both(self):
        html = render_to_string(
            "partials/email/_benefits_table.html", {"calculated_data": self._cd()}
        )
        hooks = self._hooks(html)
        self.assertEqual(hooks["irrrl_mortgage_payment_reduction"], "$611")
        self.assertEqual(hooks["payment_reduction"], "$950")
        self.assertIn("Mortgage Payment Reduction", html)
        self.assertIn("Total Monthly Reduction", html)
        self.assertIn("(includes debts paid with your skipped payments)", html)

    def test_the_soft_pull_card_keeps_its_editor_and_adds_the_mortgage_line(self):
        html = render_to_string(
            "partials/soft_pull_benefits.html",
            {"calculated_data": self._cd(), "benefits_editable": True},
        )
        hooks = self._hooks(html)
        self.assertEqual(hooks["irrrl_mortgage_payment_reduction"], "$611")
        self.assertIn('data-benefit-key="payment_reduction"', html)
        self.assertIn("Total monthly reduction (includes debts paid", html)

    def test_a_rising_house_payment_hides_only_its_own_row(self):
        cd = self._cd(irrrlMortgagePaymentChange=-30.0)
        for template in (
            "partials/email/_benefits_table.html",
            "partials/_irrrl_reductions.html",
        ):
            with self.subTest(template=template):
                html = render_to_string(template, {"calculated_data": cd})
                self.assertNotIn("irrrl_mortgage_payment_reduction", html)
                self.assertEqual(self._hooks(html)["payment_reduction"], "$950")

    def test_a_non_irrrl_quote_keeps_its_one_label(self):
        cd = figures.with_display({"calculatedData": {"paymentReduction": 950.0}})
        html = render_to_string(
            "partials/email/_benefits_table.html", {"calculated_data": cd}
        )
        self.assertIn(">Payment Reduction<", html)
        self.assertNotIn("Total Monthly Reduction", html)
