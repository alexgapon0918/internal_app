"""The 15-year option on the client page (sales_app/scenario_15yr.py).

Both columns of the panel come from the canonical engine
(services.UserFinancialStatus): the offer from the page's run, the 15-year
from the same engine run at 180 months. So the tests check three things:

* the engine's own 180-month figures -- P&I, FHA MIP from HUD's short-term
  table, APR with the VA fee waived and MIP counted -- against values found
  here independently (exact amortization and Reg Z appendix J at 50-digit
  Decimal), never by calling the code under test;
* that the panel shows exactly what an engine run at 180 months produces;
* the panel's own layout logic: affordability, equity rows, the chart, and
  the reasons it declines to show anything.
"""

from datetime import date
from decimal import Decimal, localcontext
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app import scenario_15yr as s15
from sales_app.models import BaseRate, FinancialMetrics, FinancialStatus
from sales_app.services import (
    APR_CLOSING_COST_RATE,
    MIP_ELEVEN_YEAR_PAYMENTS,
    MIP_ELEVEN_YEARS,
    MIP_LIFE_OF_LOAN,
    annual_percentage_rate,
    calculate_payment_without_escrow,
    fha_annual_mip_rate,
    fha_monthly_mip,
)
from sales_app.tests.test_add_spouse_356 import make_fin, make_user

TODAY = date(2026, 10, 19)


# ------------------------------------------------- independent arithmetic


def exact_payment(loan, annual_rate, months) -> Decimal:
    """Level payment by exact amortization, 50 digits, unrounded."""
    with localcontext() as ctx:
        ctx.prec = 50
        i = Decimal(str(annual_rate)) / 12
        growth = (1 + i) ** months
        return Decimal(str(loan)) * i * growth / (growth - 1)


def reg_z_apr(amount_financed, payment, months, mip=0, mip_months=0) -> Decimal:
    """Reg Z appendix J, actuarial method: 12 x the monthly rate at which
    `months` payments (plus `mip` for the first `mip_months`) are worth the
    amount financed. Bisection at 50 digits."""
    with localcontext() as ctx:
        ctx.prec = 50
        financed = Decimal(str(amount_financed))
        payment = Decimal(str(payment))
        mip = Decimal(str(mip))

        def present_value(i):
            pv = payment * (1 - (1 + i) ** -months) / i
            if mip_months:
                pv += mip * (1 - (1 + i) ** -mip_months) / i
            return pv

        low, high = Decimal("1e-12"), Decimal(1)
        for _ in range(200):
            mid = (low + high) / 2
            if present_value(mid) > financed:
                low = mid
            else:
                high = mid
        return (low + high) / 2 * 12


class IndependentArithmeticTests(SimpleTestCase):
    """The helpers above, pinned to published values so they cannot drift."""

    def test_reference_payments(self):
        # The shared reference suite's PMT cases (ALL/reference-suite).
        self.assertAlmostEqual(
            float(exact_payment(300_000, 0.0675, 360)), 1945.79, places=2
        )
        self.assertAlmostEqual(
            float(exact_payment(400_000, 0.0625, 360)), 2462.87, places=2
        )
        self.assertAlmostEqual(
            float(exact_payment(300_000, 0.0625, 180)), 2572.27, places=2
        )

    def test_reference_aprs(self):
        # Reference suite: FHA 30-year, MIP life of loan / 11 years.
        payment = exact_payment(305_250, 0.065, 360)
        financed = 305_250 - (300_000 * 0.04 + 5_250)
        self.assertAlmostEqual(
            float(reg_z_apr(financed, payment, 360, 137.5, 360)), 0.0776819, places=6
        )
        self.assertAlmostEqual(
            float(reg_z_apr(financed, payment, 360, 137.5, 132)), 0.075098, places=6
        )


# --------------------------------------------- the engine at 180 months


class EngineFifteenYearHandValueTests(SimpleTestCase):
    """The engine functions the 15-year column is built from, at 180 months,
    against hand values (exact amortization, Reg Z, HUD's MIP table)."""

    def test_principal_and_interest(self):
        # $300,000 at 6.25% over 15 years: 2,572.2685995005...
        self.assertAlmostEqual(
            calculate_payment_without_escrow(0.0625, 300_000, 180),
            2572.2685995005,
            places=7,
        )
        # FHA: the 1.75% upfront premium financed, $305,250.
        self.assertAlmostEqual(
            calculate_payment_without_escrow(0.0625, 305_250, 180),
            2617.2832999918,
            places=7,
        )

    def test_hud_short_term_mip_table(self):
        """ML 2023-05, terms of 15 years or less: base loan up to the national
        conforming limit is 0.15% at or below 90% LTV (11 years) and 0.40%
        above (life of loan); above it, 0.15% / 0.40% / 0.65% split at 78% and
        90%. The large-loan cases use $1,000,000, over any year's limit (#541
        ties the line to the conforming limit: $832,750 in 2026)."""
        cases = [
            ((300_000, 0.85, 180), (0.0015, MIP_ELEVEN_YEARS)),
            ((300_000, 0.90, 180), (0.0015, MIP_ELEVEN_YEARS)),
            ((300_000, 0.95, 180), (0.0040, MIP_LIFE_OF_LOAN)),
            ((1_000_000, 0.75, 180), (0.0015, MIP_ELEVEN_YEARS)),
            ((1_000_000, 0.85, 180), (0.0040, MIP_ELEVEN_YEARS)),
            ((1_000_000, 0.95, 180), (0.0065, MIP_LIFE_OF_LOAN)),
            # 181 months is past "15 years or less": the long-term table.
            ((300_000, 0.85, 181), (0.0050, MIP_ELEVEN_YEARS)),
        ]
        for args, expected in cases:
            with self.subTest(args=args):
                self.assertEqual(fha_annual_mip_rate(*args), expected)
        self.assertEqual(fha_monthly_mip(300_000, 0.0015), 37.50)
        self.assertEqual(fha_monthly_mip(300_000, 0.0040), 100.00)

    def test_fha_apr_with_mip_for_eleven_years(self):
        # 305,250 loan, 300,000 base: charges 4% x 300,000 + 5,250 UFMIP.
        payment = calculate_payment_without_escrow(0.0625, 305_250, 180)
        self.assertAlmostEqual(
            annual_percentage_rate(
                288_000, payment, 180, monthly_mip=37.50, mip_months=132
            ),
            0.0736905730,
            places=9,
        )

    def test_fha_apr_with_mip_for_the_life_of_the_loan(self):
        payment = calculate_payment_without_escrow(0.0625, 305_250, 180)
        self.assertAlmostEqual(
            annual_percentage_rate(
                288_000, payment, 180, monthly_mip=100.00, mip_months=180
            ),
            0.0778882729,
            places=9,
        )

    def test_va_apr_with_the_fee_waived(self):
        """Ruling D3: the APR is the base loan's alone ($400,000, no $8,600
        fee), 4% closing costs."""
        payment = calculate_payment_without_escrow(0.0625, 400_000, 180)
        self.assertAlmostEqual(
            annual_percentage_rate(384_000, payment, 180), 0.0689824156, places=9
        )


def _engine_at(term_months, *, level=None, **kwargs):
    """A UserFinancialStatus built the way production builds one, at a term."""
    from sales_app.services import UserFinancialStatus
    from sales_app.tests.test_va_funding_fee import _fha_data

    data = _fha_data()
    data[48] = term_months
    if level is not None:
        data[50] = level
    return UserFinancialStatus(data, **kwargs)


class EngineRunAt180MonthsTests(SimpleTestCase):
    """The whole engine at 180 months: its P&I, MIP and APR are the hand
    values for the loan it sized."""

    def test_va_cash_out(self):
        from sales_app.client_types import LEVEL_VA_CASHOUT
        from sales_app.tests.test_va_funding_fee import _mocked_db

        with _mocked_db():
            ufs = _engine_at(180, level=LEVEL_VA_CASHOUT)
        self.assertGreater(ufs.va_funding_fee, 0, "fixture must carry a VA fee")
        rate = ufs.new_rate_goodloan
        loan = float(ufs.new_loan_amount)
        # The fee stays financed in the payment...
        self.assertAlmostEqual(
            ufs.new_payment_without_escrow,
            float(exact_payment(loan, rate, 180)),
            places=6,
        )
        # ...and is waived in the APR.
        base = loan - ufs.va_funding_fee
        expected = reg_z_apr(
            base * (1 - APR_CLOSING_COST_RATE), exact_payment(base, rate, 180), 180
        )
        self.assertAlmostEqual(ufs.apr, float(expected), places=9)

    def test_fha(self):
        from sales_app.tests.test_fha_mip import _fha_pipeline_row

        with _fha_pipeline_row():
            short = _engine_at(180)
        with _fha_pipeline_row():
            long_ = _engine_at(360)
        self.assertIsNotNone(short.fha_details, "fixture must be on the FHA path")

        base = float(short.new_loan_amount) - float(short.fha_ufmip)
        ltv = base / float(short.financial_data["homeMarketValue"])
        # HUD's short-term table, not the 30-year one.
        self.assertEqual(
            (short.fha_annual_mip_rate, short.fha_mip_duration),
            fha_annual_mip_rate(base, ltv, 180),
        )
        self.assertIn(short.fha_annual_mip_rate, (0.0015, 0.0040, 0.0065))
        self.assertLess(short.fha_annual_mip_rate, long_.fha_annual_mip_rate)
        self.assertEqual(
            short.fha_monthly_mip, round(base * short.fha_annual_mip_rate / 12, 2)
        )

        rate = short.new_rate_goodloan
        pi = exact_payment(float(short.new_loan_amount), rate, 180)
        self.assertAlmostEqual(
            short.new_payment_without_escrow,
            float(pi) + short.fha_monthly_mip,
            places=6,
        )
        ufmip = float(short.fha_ufmip)
        charges = base * APR_CLOSING_COST_RATE + ufmip
        mip_months = (
            MIP_ELEVEN_YEAR_PAYMENTS
            if short.fha_mip_duration == MIP_ELEVEN_YEARS
            else 180
        )
        expected = reg_z_apr(
            float(short.new_loan_amount) - charges,
            pi,
            180,
            short.fha_monthly_mip,
            mip_months,
        )
        self.assertAlmostEqual(short.apr, float(expected), places=9)


# ----------------------------------------------------- the panel, pure


def engine_run(
    term=360,
    *,
    loan=300_000.0,
    rate=0.0675,
    escrow=450.0,
    mip=None,
    mip_rate=None,
    mip_duration=None,
    leftover=0.0,
    apr=0.07,
    **calculated,
):
    """An engine run's output, shaped as UserFinancialStatus.to_dict()."""
    pi = calculate_payment_without_escrow(rate, loan, term)
    housing = pi + (mip or 0) + escrow
    data = {
        "newLoanAmountGoodLoan": loan,
        "newRateGoodLoan": rate,
        "newPaymentGoodLoanNoEscrow": pi + (mip or 0),
        "newMortgagePaymentGoodLoan": housing,
        "newTotalPaymentGoodLoan": housing + leftover,
        "leftoverPayment": leftover,
        "estimatedMonthlyEscrow": escrow,
        "estimatedAPR": apr,
        "estimatedAnnualSalary": 120_000.0,
        "totalNonMortgagePayment": 800.0,
        "isHomeEquityLoan": False,
        "isFhaClient": mip is not None,
        "fhaMonthlyMip": mip,
        "fhaAnnualMipRate": mip_rate,
        "fhaMipDuration": mip_duration,
    }
    data.update(calculated)
    return {
        "calculatedData": data,
        "financialData": {"homeMarketValue": 450_000.0, "newTermWithGoodloan": term},
    }


def fifteen_run(**kwargs):
    kwargs.setdefault("rate", 0.0625)
    kwargs.setdefault("apr", 0.066)
    return engine_run(180, **kwargs)


class PanelForClientTests(SimpleTestCase):
    def panel(self, offer=None, fifteen=None, **kwargs):
        kwargs.setdefault("today", TODAY)
        return s15.panel_for_client(
            engine_run() if offer is None else offer,
            fifteen_run() if fifteen is None else fifteen,
            **kwargs,
        )

    def test_every_figure_is_the_engines(self):
        offer, fifteen = engine_run(leftover=120.0), fifteen_run(leftover=120.0)
        c = self.panel(offer, fifteen)["comparison"]
        for option, run in ((c.offer, offer), (c.fifteen, fifteen)):
            calc = run["calculatedData"]
            with self.subTest(months=option.months):
                self.assertEqual(float(option.annual_rate), calc["newRateGoodLoan"])
                self.assertEqual(
                    float(option.loan_amount), calc["newLoanAmountGoodLoan"]
                )
                self.assertEqual(
                    float(option.monthly_total), calc["newTotalPaymentGoodLoan"]
                )
                self.assertEqual(
                    float(option.monthly_pi), calc["newPaymentGoodLoanNoEscrow"]
                )
                self.assertEqual(float(option.apr), calc["estimatedAPR"])
                self.assertEqual(float(option.leftover_payment), 120.0)
        self.assertEqual(c.offer.months, 360)
        self.assertEqual(c.fifteen.months, 180)

    def test_nothing_is_rounded_before_display(self):
        c = self.panel()["comparison"]
        # 2,572.2685995005... -- not 2,572.27.
        self.assertAlmostEqual(float(c.fifteen.monthly_pi), 2572.2685995005, places=9)
        self.assertNotEqual(
            c.fifteen.monthly_pi, c.fifteen.monthly_pi.quantize(Decimal("0.01"))
        )

    def test_total_interest_is_exact_amortization(self):
        c = self.panel()["comparison"]
        expected = exact_payment(300_000, 0.0625, 180) * 180 - 300_000
        self.assertAlmostEqual(
            float(c.fifteen.total_interest), float(expected), places=5
        )
        self.assertAlmostEqual(float(c.fifteen.total_interest), 163008.3479, places=3)
        self.assertEqual(
            c.interest_saved, c.offer.total_interest - c.fifteen.total_interest
        )

    def test_balances_by_year(self):
        c = self.panel()["comparison"]
        self.assertEqual(len(c.equity_rows), 31)
        self.assertEqual(c.equity_rows[0].fifteen_balance, Decimal("300000.0"))
        self.assertEqual(c.equity_rows[15].fifteen_balance, 0)
        self.assertEqual(c.equity_rows[30].offer_balance, 0)
        # Year 5 by hand: the balance after 60 payments of the exact payment.
        with localcontext() as ctx:
            ctx.prec = 50
            i = Decimal("0.0625") / 12
            pmt = exact_payment(300_000, 0.0625, 180)
            hand = 300_000 * (1 + i) ** 60 - pmt * ((1 + i) ** 60 - 1) / i
        self.assertAlmostEqual(
            float(c.equity_rows[5].fifteen_balance), float(hand), places=4
        )
        self.assertEqual(
            c.equity_rows[5].fifteen_equity,
            450_000 - c.equity_rows[5].fifteen_balance,
        )
        for row in c.equity_rows[1:15]:
            self.assertGreater(row.fifteen_equity, row.offer_equity)

    def test_headline_figures(self):
        c = self.panel()["comparison"]
        self.assertEqual(c.years_sooner, 15)
        self.assertEqual(
            c.extra_per_month, c.fifteen.monthly_total - c.offer.monthly_total
        )
        self.assertEqual(c.first_payment_date, date(2026, 12, 1))
        self.assertEqual(c.offer.payoff_date, date(2056, 11, 1))
        self.assertEqual(c.fifteen.payoff_date, date(2041, 11, 1))

    def test_fha_mip_is_in_the_total_and_the_extra_per_month(self):
        offer = engine_run(mip=125.0, mip_rate=0.0050, mip_duration=MIP_ELEVEN_YEARS)
        fifteen = fifteen_run(mip=37.5, mip_rate=0.0015, mip_duration=MIP_ELEVEN_YEARS)
        panel = self.panel(offer, fifteen)
        c = panel["comparison"]
        self.assertTrue(panel["is_fha"])
        self.assertTrue(c.shows_mip)
        self.assertEqual(c.fifteen.monthly_mip, Decimal("37.5"))
        self.assertEqual(c.fifteen.mip_rate_pct, Decimal("0.15"))
        self.assertAlmostEqual(
            float(c.fifteen.monthly_total),
            float(
                c.fifteen.monthly_pi + c.fifteen.monthly_mip + c.fifteen.monthly_escrow
            ),
            places=9,
        )
        pi_gap = c.fifteen.monthly_pi - c.offer.monthly_pi
        self.assertAlmostEqual(
            float(c.extra_per_month), float(pi_gap - Decimal("87.5")), places=9
        )

    def test_the_adjustment_and_limit_are_the_callers(self):
        panel = self.panel(
            rate_adjustment_pct=Decimal("-0.25"), dti_limit_pct=Decimal("30")
        )
        c = panel["comparison"]
        self.assertEqual(c.rate_adjustment_pct, Decimal("-0.25"))
        self.assertEqual(c.affordability.limit_pct, Decimal("30"))
        self.assertTrue(c.affordability.flagged)

    def test_affordability_is_the_monthly_total_over_income(self):
        c = self.panel(client_level=1)["comparison"]
        self.assertEqual(
            c.affordability.dti_15_pct,
            (c.fifteen.monthly_total / 100).quantize(Decimal("0.1")),
        )

    def test_irrrl_counts_the_debts_it_leaves_in_place(self):
        va = self.panel(client_level=1)["comparison"]
        irrrl = self.panel(client_level=2)["comparison"]
        # $800 more a month against $10,000 of income is 8 points.
        self.assertEqual(
            irrrl.affordability.dti_15_pct - va.affordability.dti_15_pct,
            Decimal("8.0"),
        )

    def test_unticked_debt_counts_against_income_once(self):
        # $300 a month left unticked against $10,000 of income is 3 points,
        # for a cash-out and for an IRRRL. The merged result's
        # totalNonMortgagePayment already holds the $300, so the IRRRL must
        # add the ticked planNonMortgagePayment, not it.
        unticked = {"untickedDebtPayment": 300.0}
        for level, extra in (
            (1, {}),
            (2, {"planNonMortgagePayment": 800.0, "totalNonMortgagePayment": 1100.0}),
        ):
            with self.subTest(level=level):
                before = self.panel(client_level=level)["comparison"]
                after = self.panel(engine_run(**unticked, **extra), client_level=level)[
                    "comparison"
                ]
                self.assertEqual(
                    after.affordability.dti_15_pct - before.affordability.dti_15_pct,
                    Decimal("3.0"),
                )
                self.assertEqual(
                    after.fifteen.monthly_total, before.fifteen.monthly_total
                )

    def test_no_income_on_file(self):
        c = self.panel(engine_run(estimatedAnnualSalary=None))["comparison"]
        self.assertEqual(
            c.affordability.message, "Can't check affordability: no income on file"
        )

    def test_unknown_home_value_reports_balances_not_equity(self):
        offer = engine_run()
        offer["financialData"]["homeMarketValue"] = 0
        panel = self.panel(offer)
        self.assertIsNone(panel["comparison"].home_value)
        self.assertIsNone(panel["comparison"].equity_rows[5].offer_equity)
        self.assertEqual(panel["chart"]["measure"], "balance")

    def test_no_offer_degrades_to_a_reason(self):
        for data in (
            None,
            {},
            engine_run(newLoanAmountGoodLoan=0),
            engine_run(newLoanAmountGoodLoan=None),
            engine_run(newRateGoodLoan=None),
        ):
            with self.subTest(data=data):
                panel = s15.panel_for_client(data, fifteen_run(), today=TODAY)
                self.assertFalse(panel["available"])
                self.assertIn("No offer on file", panel["reason"])

    def test_no_fifteen_year_run_degrades_to_a_reason(self):
        for fifteen in (None, {}, engine_run(360), fifteen_run(newRateGoodLoan=None)):
            with self.subTest(fifteen=fifteen):
                panel = s15.panel_for_client(engine_run(), fifteen, today=TODAY)
                self.assertFalse(panel["available"])
                self.assertIn("couldn't be calculated", panel["reason"])

    def test_home_equity_loans_are_left_out(self):
        panel = self.panel(engine_run(isHomeEquityLoan=True))
        self.assertFalse(panel["available"])
        self.assertIn("home-equity loan", panel["reason"])

    def test_an_offer_already_15_years_is_not_compared_with_itself(self):
        self.assertFalse(self.panel(engine_run(180))["available"])


class RateTests(SimpleTestCase):
    def test_the_adjustment_is_one_named_constant(self):
        self.assertEqual(s15.FIFTEEN_YEAR_RATE_ADJUSTMENT_PCT, Decimal("-0.50"))
        self.assertEqual(s15.fifteen_year_rate(Decimal("0.0675")), Decimal("0.0625"))

    def test_adjustment_comes_from_the_caller(self):
        self.assertEqual(s15.fifteen_year_rate("0.0675", "-0.75"), Decimal("0.0600"))
        self.assertEqual(s15.fifteen_year_rate("0.0675", "0"), Decimal("0.0675"))

    def test_never_below_zero(self):
        self.assertEqual(s15.fifteen_year_rate("0.0025", "-0.50"), Decimal("0"))

    def test_the_engine_input_is_a_percent(self):
        self.assertEqual(s15.fifteen_year_quoted_rate_pct(0.0725), 6.75)


class AffordabilityTests(SimpleTestCase):
    def check(self, fifteen_payment, income=10_000, other=2_000, limit=50):
        return s15.affordability(
            monthly_income=income,
            other_monthly_debts=other,
            offer_payment=Decimal("2000"),
            fifteen_payment=Decimal(fifteen_payment),
            limit_pct=limit,
        )

    def test_exactly_at_the_limit_passes(self):
        result = self.check("3000.00")  # (2,000 + 3,000) / 10,000 = 50.00%
        self.assertEqual(result.state, "ok")
        self.assertFalse(result.flagged)
        self.assertEqual(result.dti_15_pct, Decimal("50.0"))

    def test_a_cent_over_the_limit_is_flagged(self):
        result = self.check("3000.01")
        self.assertEqual(result.state, "over_limit")
        self.assertTrue(result.flagged)
        self.assertIn("above the 50% limit", result.message)

    def test_the_limit_is_the_callers(self):
        self.assertTrue(self.check("2600", limit=45).flagged)
        self.assertFalse(self.check("2600", limit=50).flagged)

    def test_both_over_says_so(self):
        result = self.check("4000", other=4_000)
        self.assertTrue(result.flagged)
        self.assertIn("Both options are above the 50% limit", result.message)

    def test_unknown_income_is_cant_check_and_assumes_nothing(self):
        for income in (None, 0, "", "not a number"):
            with self.subTest(income=income):
                result = self.check("3000", income=income)
                self.assertEqual(result.state, "unknown")
                self.assertEqual(
                    result.message, "Can't check affordability: no income on file"
                )
                self.assertIsNone(result.dti_15_pct)
                self.assertIsNone(result.dti_offer_pct)
                self.assertFalse(result.flagged)


class ChartTests(SimpleTestCase):
    def test_one_point_per_year_for_each_line_inside_the_plot(self):
        panel = s15.panel_for_client(engine_run(), fifteen_run(), today=TODAY)
        chart = panel["chart"]
        self.assertEqual(chart["measure"], "equity")
        for key in ("offer_points", "fifteen_points"):
            pairs = [p.split(",") for p in chart[key].split()]
            self.assertEqual(len(pairs), 31)
            for x, y in pairs:
                self.assertTrue(chart["plot_left"] <= float(x) <= chart["plot_right"])
                self.assertTrue(0 <= float(y) <= chart["plot_bottom"])
        self.assertEqual(chart["y_ticks"][0]["label"], "$0")
        self.assertEqual(
            [t["label"] for t in chart["x_ticks"]],
            ["0", "5", "10", "15", "20", "25", "30"],
        )


# --------------------------------------------------------- the page


# SECURE_SSL_REDIRECT is True in production settings; see test_add_spouse_356.
@override_settings(SECURE_SSL_REDIRECT=False)
class ClientPageFifteenYearPanelTests(TestCase):
    databases = ["default", "for_auth"]

    def setUp(self):
        # Same login scaffolding as test_file_base_rate.RatePageTestCase.
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)
        self.rep = get_user_model().objects.create_user(
            username="fifteenrep", password="pw12345!"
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
        BaseRate.objects.update_or_create(
            client_type="irrrl", defaults={"base_rate": Decimal("0.06750")}
        )

    def get(self, user):
        return self.client.get(reverse("user_detail", args=[user.user_id]))

    def with_offer(self, user, **overrides):
        """An IRRRL file the engine sizes a new loan for. The IRRRL loan is
        built on mortgageHighestBalance, which make_fin leaves empty.

        It needs a FICO too: a file with none has no offer to compare against
        (CALC-09 -- it used to be priced silently at the worst tier)."""
        user.fico = 720
        user.save(update_fields=["fico"])
        fields = dict(
            level=2,
            new_term_with_goodloan=360,
            mortgage_highest_balance=302302,
            property_taxes=3600,
        )
        fields.update(overrides)
        return make_fin(user, **fields)

    def test_a_client_with_an_offer_gets_the_panel(self):
        client = make_user("Fifteen", "Offer")
        self.with_offer(client)
        response = self.get(client)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="fifteenYearOption"')
        self.assertContains(response, "15-year option")
        self.assertContains(response, "Interest saved with 15 years")
        self.assertContains(response, "Extra per month for 15 years")
        self.assertContains(response, "30-year offer")
        self.assertContains(response, 'id="fifteenYearMonthlyTotal"')
        self.assertContains(response, 'class="fy-chart"')
        self.assertNotContains(response, 'id="fifteenYearUnavailable"')
        panel = response.context["fifteen_year"]
        self.assertTrue(panel["available"])
        self.assertEqual(panel["comparison"].offer.months, 360)
        # Rates to three decimals.
        c = panel["comparison"]
        self.assertContains(response, f"<td>{c.offer.rate_pct:.3f}%</td>")
        self.assertContains(response, f"<td>{c.fifteen.rate_pct:.3f}%</td>")

    def test_the_offer_column_is_the_pages_own_quote(self):
        client = make_user("Fifteen", "Same")
        self.with_offer(client)
        response = self.get(client)
        calc = response.context["calculated_data"]["calculatedData"]
        offer = response.context["fifteen_year"]["comparison"].offer
        self.assertEqual(float(offer.monthly_total), calc["newTotalPaymentGoodLoan"])
        self.assertEqual(float(offer.apr), calc["estimatedAPR"])
        self.assertEqual(float(offer.annual_rate), calc["newRateGoodLoan"])

    def test_the_panel_is_an_engine_run_at_180_months(self):
        """The 15-year column against the engine run the ordinary way: the
        file saved at 180 months and quoted at the offer's rate less half a
        point, priced by get_user_financial_data like any client."""
        from sales_app.views import get_user_financial_data

        client = make_user("Fifteen", "Engine")
        fin = self.with_offer(client)
        panel = self.get(client).context["fifteen_year"]
        fifteen = panel["comparison"].fifteen
        offer_rate = panel["comparison"].offer.annual_rate

        FinancialStatus.objects.filter(pk=fin.pk).update(
            new_term_with_goodloan=180,
            quoted_rate=offer_rate * 100 - Decimal("0.50"),
        )
        run = get_user_financial_data(client.user_id)["calculated_data"]
        calc = run["calculatedData"]

        self.assertEqual(run["financialData"]["newTermWithGoodloan"], 180)
        self.assertEqual(fifteen.months, 180)
        self.assertAlmostEqual(
            float(fifteen.annual_rate), calc["newRateGoodLoan"], places=12
        )
        self.assertAlmostEqual(
            float(fifteen.annual_rate), float(offer_rate) - 0.005, places=12
        )
        for figure, key in (
            (fifteen.loan_amount, "newLoanAmountGoodLoan"),
            (fifteen.monthly_total, "newTotalPaymentGoodLoan"),
            (fifteen.monthly_escrow, "estimatedMonthlyEscrow"),
            (fifteen.leftover_payment, "leftoverPayment"),
            (fifteen.apr, "estimatedAPR"),
        ):
            with self.subTest(key=key):
                self.assertAlmostEqual(float(figure), calc[key], places=9)
        self.assertAlmostEqual(
            float(fifteen.monthly_pi + fifteen.monthly_mip),
            calc["newPaymentGoodLoanNoEscrow"],
            places=9,
        )
        # The total is the sum of the rows the panel prints.
        self.assertAlmostEqual(
            float(
                fifteen.monthly_pi
                + fifteen.monthly_mip
                + fifteen.monthly_escrow
                + fifteen.leftover_payment
            ),
            calc["newTotalPaymentGoodLoan"],
            places=9,
        )
        self.assertGreater(fifteen.monthly_escrow, 0, "fixture should carry escrow")

    @override_settings(SCENARIO_15YR_RATE_ADJUSTMENT_PCT="-0.25")
    def test_the_rate_setting_prices_the_engine_run(self):
        client = make_user("Fifteen", "Setting")
        self.with_offer(client)
        c = self.get(client).context["fifteen_year"]["comparison"]
        self.assertAlmostEqual(
            float(c.fifteen.annual_rate),
            float(c.offer.annual_rate) - 0.0025,
            places=12,
        )

    def test_no_income_says_it_cannot_check(self):
        client = make_user("Fifteen", "Noincome")
        self.with_offer(client)
        response = self.get(client)
        self.assertContains(
            response, "Can&#x27;t check affordability: no income on file"
        )
        self.assertContains(response, 'data-state="unknown"')

    def test_a_dti_on_file_is_checked_against_the_limit(self):
        client = make_user("Fifteen", "Dti")
        self.with_offer(client)
        FinancialMetrics.objects.create(user=client, debt_to_income=30)
        response = self.get(client)
        panel = response.context["fifteen_year"]
        self.assertTrue(panel["available"])
        self.assertIn(panel["comparison"].affordability.state, ("ok", "over_limit"))
        self.assertContains(response, "Affordability:")

    @override_settings(SCENARIO_15YR_DTI_LIMIT_PCT="1")
    def test_the_limit_setting_reaches_the_page(self):
        client = make_user("Fifteen", "Limit")
        self.with_offer(client)
        FinancialMetrics.objects.create(user=client, debt_to_income=30)
        response = self.get(client)
        self.assertContains(response, 'data-state="over_limit"')
        self.assertContains(response, "above the 1% limit")

    def test_no_offer_degrades_cleanly(self):
        client = make_user("Fifteen", "Nooffer")
        make_fin(
            client,
            level=2,
            new_term_with_goodloan=360,
            mortgage_overall_balance=0,
            mortgage_monthly_payment=0,
        )
        response = self.get(client)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="fifteenYearOption"')
        self.assertContains(response, 'id="fifteenYearUnavailable"')
        self.assertNotContains(response, "Interest saved with 15 years")

    def test_a_failure_in_the_panel_does_not_break_the_page(self):
        client = make_user("Fifteen", "Broken")
        self.with_offer(client)
        with patch(
            "sales_app.scenario_15yr.panel_for_client", side_effect=RuntimeError("boom")
        ), self.assertLogs("sales_app.views", level="ERROR"):
            response = self.get(client)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "couldn&#x27;t be calculated")

    def test_the_15_year_run_saves_nothing(self):
        client = make_user("Fifteen", "Unsaved")
        fin = self.with_offer(client)
        self.get(client)
        fin.refresh_from_db()
        self.assertEqual(fin.new_term_with_goodloan, 360)
        self.assertIsNone(fin.quoted_rate)
