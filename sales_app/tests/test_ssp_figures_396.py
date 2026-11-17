"""EXSTNGIMPL-396 -- the printed client sheet (SSP) for client 365707.

Her book printed

    $7,007 current payments - $3,269 GoodLoan payment + $-991 tax = $2,747

The tax cell was back-computed in the template as savings + GoodLoan payment -
current payments. The book is a hybrid (views.get_user_financial_data_for_book):
"current payments" counts every account on the soft pull, ticked or not, while
the GoodLoan plan and the saving count only the ticked ones. The unticked
accounts' $991 a month was in the first term and nowhere else, so it printed as
negative tax. Debt the loan is too small to absorb (leftoverPayment) has the
same shape on any surface that prints totalLiabilityPayment as "GoodLoan
payment".

The fixture below is her file rebuilt through the real engine: an FHA cash-out
on a $425,000 home, first mortgage at 7.78%, an offer at 6.75%, a $390,000
loan, and $55,600 of unticked debt carrying $991 a month. It reproduces her
sheet to the dollar: $7,007, $3,269, $2,747 -- and, before this fix, $-991.
"""

import re
from types import SimpleNamespace
from unittest.mock import patch

from django.template.loader import render_to_string
from django.test import SimpleTestCase, override_settings

from sales_app import figures, views
from sales_app.client_types import LEVEL_CONVENTIONAL, LEVEL_FHA
from sales_app.services import UserFinancialStatus
from sales_app.ssp_figures import (
    BOOK_EXCLUDED_DEBT_BALANCE,
    BOOK_EXCLUDED_DEBT_PAYMENT,
    build_cash_equation,
    build_non_mortgage_payment_share,
    build_savings_equation,
    build_show_low_rate_copy,
    build_unpaid_debt,
)
from sales_app.tests.test_leftover_payment_by_product import _mocked_db
from sales_app.utils.pdf_utils import prepare_book_context

USER_ID = 365707
UNTICKED_BALANCE = 55_600
UNTICKED_PAYMENT = 991
# EXSTNGIMPL-355 fixtures. 365707's own unticked $55.6K is assumed to hold no
# student loans: her page-12 category shares sum to exactly $4,995 =
# $7,007 - $2,012 mortgage, so nothing unclassified sits in her current total.
STUDENT_BALANCE = 40_000
STUDENT_PAYMENT = 450
_STUDENT_ROWS = {"on": False}

BOOK_TEMPLATES = ("pdf_book.html", "pdf_short_book.html")
ALL_TEMPLATES = BOOK_TEMPLATES + ("one_pagers.html", "rebuttals.html")


def _her_file(
    level=LEVEL_FHA,
    unticked_balance=0,
    unticked_payment=0,
    rate=7.78,
    student_payment_in_total=0,
):
    """Positional engine input shaped like 365707.

    The unticked accounts go in as revolving debt, the way
    _build_full_financial_result adds them on top of FinancialStatus.
    Student loans (EXSTNGIMPL-355) are recorded in the student columns
    whether or not they are ticked; `student_payment_in_total` is the student
    payment carried in the monthly_payment aggregate (ticked rows, or the
    unticked rows _build_full_financial_result adds).
    """
    data = [0] * 53
    data[0] = USER_ID
    data[1] = "Sample"
    data[2] = "Client"
    data[4] = "client@example.com"
    data[6] = "197001"
    data[11] = 760  # fico
    data[12] = USER_ID
    data[13] = USER_ID
    data[15] = 425_000  # home value
    data[17] = 7_374  # property taxes / yr
    data[20] = (
        6_016 + unticked_payment + student_payment_in_total
    )  # total monthly payment
    non_mortgage = 163_000 + unticked_balance
    data[21] = non_mortgage
    data[22] = non_mortgage
    data[23] = 212_000  # mortgage overall balance
    data[24] = 260_000
    data[26] = 212_000  # mortgage highest balance
    data[27] = 2_012
    data[28] = 2_012
    data[29] = "20160801"
    data[31] = rate  # current mortgage rate
    data[32] = 360
    data[34] = 70_000 + unticked_balance  # revolving
    data[35] = 1_500 + unticked_payment
    data[38] = 38_000  # installment
    data[39] = 38_000
    data[40] = 1_104
    data[43] = 55_000  # auto
    data[44] = 1_400
    if student_payment_in_total or _STUDENT_ROWS.get("on"):
        data[46] = STUDENT_BALANCE
        data[47] = STUDENT_PAYMENT
    data[48] = 360  # new term
    data[50] = level
    data[51] = 1_500  # insurance / yr
    return data


def _engine(data, consolidate_student_loans=False):
    # Her printed offer was 6.75%: base 6.25% + the old hardcoded 0.5% LTV
    # surcharge above 90%. Rates now come from the rate sheets, which move with
    # every refresh, so her rate is pinned: these tests check how the SSP lays
    # out and adds up the figures, not how the loan is priced.
    #
    # Sized without ISA-08's 80% FHA cash-out cap (#512): the figures below are
    # her sheet as printed, a $390,000 loan on a $425,000 home. Under the cap
    # the loan is $340,000 and $1,228/mo of her payments stay outside it, which
    # is a different sheet; the cap's own tests are in test_fha_loan_amount.
    # These tests check how the SSP lays out and adds up whatever the engine
    # sizes.
    with _mocked_db(), patch(
        "sales_app.services.get_base_rate", return_value=0.0625
    ), patch(
        "sales_app.services.calculate_new_rate", return_value=0.0675
    ), override_settings(
        FHA_CASHOUT_LTV_CAP_ENABLED=False
    ):
        return UserFinancialStatus(
            data, consolidate_student_loans=consolidate_student_loans
        ).to_dict()


def _book_context(
    level=LEVEL_FHA, unticked=True, rate=7.78, hybrid=True, students=None
):
    """The context the real book views build, from the real engine output.

    Only the database reads are replaced: the ticked-only engine run
    get_user_financial_data loads (_ticked_financial_result), the
    ticked-plus-unticked run _build_full_financial_result builds, the base-rate
    override, deed record, text-column and provenance lookups, and the stored
    login.

    hybrid=False: nothing unticked, so _build_full_financial_result has no
    all-debts run to return.

    students (EXSTNGIMPL-355):
      None      no student loans (365707).
      "kept"    the default since PR #233/#235: student rows unticked, not
                consolidated. FinancialStatus records them; only the full run's
                monthly_payment carries their payment (the unticked totals).
      "opted"   the rep ticked them: consolidated, payment in both runs.
    """
    _STUDENT_ROWS["on"] = students is not None
    try:
        consolidate = students == "opted"
        included = _engine(
            _her_file(
                level,
                rate=rate,
                student_payment_in_total=STUDENT_PAYMENT if consolidate else 0,
            ),
            consolidate,
        )
        full = _engine(
            _her_file(
                level,
                unticked_balance=UNTICKED_BALANCE if unticked else 0,
                unticked_payment=UNTICKED_PAYMENT if unticked else 0,
                rate=rate,
                student_payment_in_total=STUDENT_PAYMENT if students else 0,
            ),
            consolidate,
        )
    finally:
        _STUDENT_ROWS["on"] = False
    user = SimpleNamespace(
        user_id=USER_ID,
        first_name="Sample",
        last_name="Client",
        address="1 Test St",
        city="Testville",
        state="MD",
        zip_code="20745",
        birth_date="197001",
    )
    included_result = {
        "user": user,
        # The columns CALC-09's input check reads before a book is built
        # (input_requirements.require); the same figures _her_file passes
        # the engine.
        "financial_status": SimpleNamespace(
            financial_status_id=1,
            requested_cash_out=None,
            level=level,
            mortgage_overall_balance=212_000,
            mortgage_monthly_payment=2_012,
            purchase_date="2016-08-01",
            purchase_price=None,
            original_loan_amount=None,
            disability_verified=None,
        ),
        "calculated_data": included,
    }
    credentials = {
        "username_database": "sampleclient",
        "password_database": "SamplePassw0rd",
        "has_cognito_account": True,
    }
    with patch.object(
        views, "_ticked_financial_result", return_value=included_result
    ), patch.object(
        views, "_build_full_financial_result", return_value=full if hybrid else None
    ), patch.object(
        views, "get_base_rate_override", return_value=None
    ), patch.object(
        views, "_property_record_for", return_value=None
    ), patch.object(
        # Copies text columns off the stored row, which this stand-in lacks.
        views,
        "_restore_text_display_fields",
    ), patch.object(
        views.provenance, "map_for", return_value={}
    ), patch.object(
        views, "generate_credentials", return_value=credentials
    ):
        context = prepare_book_context(
            USER_ID, views.get_user_financial_data_for_book, for_pdf_book=hybrid
        )
    context.update(client_level=level, qr_image_base64="", current_age=56)
    return context


def _terms(html):
    """The savings row as printed: {term: dollars}."""
    found = re.findall(r'data-ssp-term="(\w+)">\$([-\d,]+)<', html)
    return {name: int(value.replace(",", "")) for name, value in found}


def _cash(html):
    found = re.findall(r'data-ssp-cash="(\w+)">\$([\d,]+)K<', html)
    return {name: int(value.replace(",", "")) for name, value in found}


class HerSheetTests(SimpleTestCase):
    """365707 rebuilt: the savings page now reads as an honest sum."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.context = _book_context()
        cls.rendered = {t: render_to_string(t, cls.context) for t in ALL_TEMPLATES}

    def test_the_fixture_reproduces_her_sheet(self):
        calc = self.context["calculated_data"]["calculatedData"]
        self.assertEqual(round(calc["totalMonthlyPayment"]), 7_007)
        self.assertEqual(round(calc["totalLiabilityPayment"]), 3_269)
        self.assertEqual(round(calc["totalMonthlySavingsWithTaxes"]), 2_747)
        self.assertAlmostEqual(calc["newRateGoodLoan"], 0.0675)
        # What the old template printed in the tax cell.
        self.assertEqual(2_747 + 3_269 - 7_007, -991)

    def test_the_book_prints_the_unticked_payments_as_their_own_line(self):
        for template in BOOK_TEMPLATES:
            with self.subTest(template=template):
                terms = _terms(self.rendered[template])
                self.assertEqual(
                    terms,
                    {
                        "current": 7_007,
                        "goodloan": 3_269,
                        "unpaid": UNTICKED_PAYMENT,
                        "tax": 0,
                        "total": 2_747,
                    },
                )
                self.assertIn(
                    "PAYMENTS ON DEBTS THIS LOAN DOESN’T PAY OFF",
                    self.rendered[template],
                )

    def test_the_terms_add_up_to_the_printed_total(self):
        for template in BOOK_TEMPLATES:
            with self.subTest(template=template):
                t = _terms(self.rendered[template])
                self.assertEqual(
                    t["current"] - t["goodloan"] - t["unpaid"] + t["tax"], t["total"]
                )
                # The headline above the equation is the same total.
                self.assertIn(
                    'class="monthly-page-title" contenteditable="true">'
                    '<span data-figure="monthly_savings">$2,747</span><',
                    self.rendered[template],
                )

    def test_no_negative_tax_saving_anywhere(self):
        for template, html in self.rendered.items():
            with self.subTest(template=template):
                self.assertNotIn("$-991", html)
                self.assertGreaterEqual(_terms(html).get("tax", 0), 0)

    def test_the_one_pager_prints_the_same_equation(self):
        eq = self.context["savings_equation"]
        html = self.rendered["one_pagers.html"]
        row = html[
            html.index("goodloan Payment") : html.index(
                "Total Monthly Savings", html.index("goodloan Payment")
            )
        ]
        values = [
            int(v.replace(",", ""))
            for v in re.findall(r'class="pay-value">\$([-\d,]+)<', row)
        ]
        # unpaid, tax, total follow the GoodLoan payment in that order.
        self.assertEqual(values, [eq["unpaid_payment"], eq["tax_savings"], eq["total"]])
        self.assertIn("Payments on debts this loan doesn’t pay off", html)

    def test_the_rebuttals_split_is_saving_plus_tax(self):
        html = self.rendered["rebuttals.html"]
        self.assertNotIn("$-991", html)
        eq = self.context["savings_equation"]
        self.assertEqual(eq["before_tax"] + eq["tax_savings"], eq["total"])

    def test_cash_available_parts_add_up(self):
        for template in BOOK_TEMPLATES:
            with self.subTest(template=template):
                cash = _cash(self.rendered[template])
                self.assertEqual(cash, {"additional": 35, "debt": 163, "total": 198})
                self.assertNotIn(
                    ">$233K<",
                    self.rendered[template].split("estimated additional")[-1][:600],
                )

    def test_cash_equation_from_the_context(self):
        self.assertEqual(
            self.context["cash_equation"],
            {"additional": "$35K", "debt": "$163K", "total": "$198K"},
        )

    def test_non_mortgage_share_matches_the_category_shares(self):
        shown = sum(item["pct"] for item in self.context["chart_payment"])
        # Whole, as every share prints (figures.share_label).
        self.assertEqual(
            self.context["non_mortgage_payment_pct"], figures.share_label(shown)
        )
        for template in BOOK_TEMPLATES:
            with self.subTest(template=template):
                self.assertIn(
                    "payment is <span>{}%</span>".format(figures.share_label(shown)),
                    self.rendered[template],
                )

    def test_no_super_low_rate_copy_at_7_78_against_6_75(self):
        self.assertFalse(self.context["show_low_rate_copy"])
        for template in BOOK_TEMPLATES:
            with self.subTest(template=template):
                html = self.rendered[template].lower()
                self.assertNotIn("super low", html)
                self.assertNotIn("fantastic", html)

    def test_accounts_are_not_all_paid_off(self):
        self.assertEqual(
            self.context["unpaid_debt"],
            {
                "balance": UNTICKED_BALANCE,
                "remains": True,
                "kept_student_balance": 0,
                "keeps_student_loans": False,
            },
        )
        for template in ("pdf_book.html", "pdf_short_book.html", "rebuttals.html"):
            with self.subTest(template=template):
                html = self.rendered[template]
                self.assertNotRegex(html, r"(?i)all [\d,]+ accounts")
                self.assertNotRegex(html, r"(?i)all your accounts")
                self.assertIn("$55,600 stays outside this loan", html)

    def test_the_chart_goodloan_payment_matches_the_savings_page(self):
        for template in BOOK_TEMPLATES:
            with self.subTest(template=template):
                html = self.rendered[template]
                self.assertIn('<p class="item-value">$3,269</p>', html)


class LeftoverFromTheCapTests(SimpleTestCase):
    """The other route to the same defect: a loan too small for the debt.

    Conventional's 80% cap leaves part of her ticked debt unconsolidated, so
    totalLiabilityPayment carries leftoverPayment. No unticked accounts.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.context = _book_context(LEVEL_CONVENTIONAL, unticked=False)
        cls.calc = cls.context["calculated_data"]["calculatedData"]
        cls.rendered = {t: render_to_string(t, cls.context) for t in ALL_TEMPLATES}

    def test_the_fixture_has_a_leftover(self):
        self.assertGreater(self.calc["leftoverPayment"], 0)
        self.assertGreater(self.calc["leftoverBalance"], 0)

    def test_the_leftover_is_the_unpaid_line_and_the_sum_holds(self):
        for template in BOOK_TEMPLATES:
            with self.subTest(template=template):
                t = _terms(self.rendered[template])
                self.assertEqual(
                    t["goodloan"], round(self.calc["newMortgagePaymentGoodLoan"])
                )
                self.assertEqual(t["unpaid"], round(self.calc["leftoverPayment"]))
                self.assertGreaterEqual(t["tax"], 0)
                self.assertEqual(
                    t["current"] - t["goodloan"] - t["unpaid"] + t["tax"], t["total"]
                )

    def test_the_accounts_copy_names_the_leftover(self):
        html = self.rendered["pdf_book.html"]
        self.assertIn(
            "${:,} stays outside this loan".format(round(self.calc["leftoverBalance"])),
            html,
        )


class NothingLeftOverTests(SimpleTestCase):
    """Everything ticked, everything absorbed: four terms, original copy."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.context = _book_context(unticked=False, rate=5.0)
        cls.rendered = {t: render_to_string(t, cls.context) for t in BOOK_TEMPLATES}

    def test_no_unpaid_line(self):
        for template in BOOK_TEMPLATES:
            with self.subTest(template=template):
                t = _terms(self.rendered[template])
                self.assertNotIn("unpaid", t)
                self.assertEqual(t["current"] - t["goodloan"] + t["tax"], t["total"])
                self.assertNotIn(
                    "monthly-expenses-flex-row--five", self.rendered[template]
                )

    def test_low_rate_copy_returns_when_the_rate_is_low(self):
        self.assertTrue(self.context["show_low_rate_copy"])
        for template in BOOK_TEMPLATES:
            with self.subTest(template=template):
                self.assertIn("super low", self.rendered[template])

    def test_all_accounts_paid_off_copy_stays(self):
        self.assertFalse(self.context["unpaid_debt"]["remains"])
        self.assertRegex(
            self.rendered["pdf_book.html"], r"(?i)all (?:[\d,]+|your) accounts paid off"
        )


class SavingsEquationUnitTests(SimpleTestCase):
    def _calc(self, **overrides):
        calc = {
            "totalMonthlyPayment": 7_007.0,
            "newMortgagePaymentGoodLoan": 3_268.6,
            "totalLiabilityPayment": 3_268.6,
            "leftoverPayment": 0.0,
            "monthlyTaxSavings": 0.0,
            "totalMonthlySavingsWithTaxes": 2_747.4,
            BOOK_EXCLUDED_DEBT_PAYMENT: 991.0,
        }
        calc.update(overrides)
        return calc

    def _assert_sums(self, eq):
        self.assertEqual(
            eq["current"]
            - eq["goodloan_payment"]
            - eq["unpaid_payment"]
            + eq["tax_savings"],
            eq["total"],
        )

    def test_her_figures(self):
        eq = build_savings_equation(self._calc())
        self.assertEqual(
            (
                eq["current"],
                eq["goodloan_payment"],
                eq["unpaid_payment"],
                eq["tax_savings"],
                eq["total"],
            ),
            (7_007, 3_269, 991, 0, 2_747),
        )
        self.assertTrue(eq["show_unpaid"])
        self._assert_sums(eq)

    def test_tax_is_never_negative(self):
        eq = build_savings_equation(self._calc(monthlyTaxSavings=-991.0))
        self.assertEqual(eq["tax_savings"], 0)

    def test_a_positive_tax_saving_prints_as_itself(self):
        eq = build_savings_equation(
            self._calc(monthlyTaxSavings=42.0, totalMonthlySavingsWithTaxes=2_789.4)
        )
        self.assertEqual(eq["tax_savings"], 42)
        self._assert_sums(eq)

    def test_leftover_inside_the_liability_payment(self):
        eq = build_savings_equation(
            self._calc(
                totalLiabilityPayment=4_259.6,
                leftoverPayment=991.0,
                **{BOOK_EXCLUDED_DEBT_PAYMENT: 0.0},
                totalMonthlyPayment=7_007.0,
            )
        )
        self.assertEqual((eq["goodloan_payment"], eq["unpaid_payment"]), (3_269, 991))
        self._assert_sums(eq)

    def test_rounding_never_breaks_the_sum(self):
        for cents in range(0, 100, 7):
            with self.subTest(cents=cents):
                eq = build_savings_equation(
                    self._calc(
                        totalMonthlyPayment=7_006.5 + cents / 100,
                        newMortgagePaymentGoodLoan=3_268.5 + cents / 100,
                        totalLiabilityPayment=3_268.5 + cents / 100,
                        totalMonthlySavingsWithTaxes=2_747.0 - cents / 100,
                        **{BOOK_EXCLUDED_DEBT_PAYMENT: 990.5 + cents / 100},
                    )
                )
                self._assert_sums(eq)
                self.assertGreaterEqual(eq["unpaid_payment"], 0)

    def test_no_unpaid_line_when_nothing_is_left(self):
        eq = build_savings_equation(
            self._calc(totalMonthlyPayment=6_016.0, **{BOOK_EXCLUDED_DEBT_PAYMENT: 0.0})
        )
        self.assertFalse(eq["show_unpaid"])
        self.assertEqual(eq["unpaid_payment"], 0)
        self._assert_sums(eq)

    def test_older_cached_results_without_the_mortgage_only_key(self):
        calc = self._calc(totalLiabilityPayment=4_259.6, leftoverPayment=991.0)
        del calc["newMortgagePaymentGoodLoan"]
        calc[BOOK_EXCLUDED_DEBT_PAYMENT] = 0.0
        eq = build_savings_equation(calc)
        self.assertEqual(eq["goodloan_payment"], 3_269)
        self._assert_sums(eq)

    def test_half_dollars_round_up_like_the_headline(self):
        # floatformat:0 prints 2,746.5 as 2,747; the equation must agree.
        eq = build_savings_equation(self._calc(totalMonthlySavingsWithTaxes=2_746.5))
        self.assertEqual(eq["total"], 2_747)


class OtherFigureUnitTests(SimpleTestCase):
    def test_unpaid_balance_adds_leftover_and_unticked(self):
        self.assertEqual(
            build_unpaid_debt(
                {"leftoverBalance": 100.0, BOOK_EXCLUDED_DEBT_BALANCE: 55_500.0}
            ),
            {
                "balance": 55_600,
                "remains": True,
                "kept_student_balance": 0,
                "keeps_student_loans": False,
            },
        )
        self.assertEqual(
            build_unpaid_debt({"leftoverBalance": 0}),
            {
                "balance": 0,
                "remains": False,
                "kept_student_balance": 0,
                "keeps_student_loans": False,
            },
        )

    def test_cash_equation_rounds_in_one_unit(self):
        eq = build_cash_equation(
            {"totalAvailableCashOut": 197_731.0, "additionalCashAvailable": 35_420.0}
        )
        self.assertEqual(eq, {"additional": "$35K", "debt": "$163K", "total": "$198K"})
        self.assertIsNone(build_cash_equation({"totalAvailableCashOut": -1}))
        self.assertEqual(
            build_cash_equation(
                {
                    "totalAvailableCashOut": 1_234_567.0,
                    "additionalCashAvailable": 234_567.0,
                }
            ),
            {"additional": "$0.23M", "debt": "$1M", "total": "$1.23M"},
        )

    def test_payment_share_is_the_sum_of_the_shares(self):
        self.assertEqual(
            build_non_mortgage_payment_share(
                [{"pct": 30.1}, {"pct": 24.0}, {"pct": 17.1}]
            ),
            "71",  # shares print whole (2026-10-22)
        )

    def test_low_rate_copy_needs_a_known_rate_at_or_below_the_offer(self):
        offer = {"newRateGoodLoan": 0.0675}
        self.assertFalse(build_show_low_rate_copy({"mortgageCurrentRate": 7.78}, offer))
        self.assertTrue(build_show_low_rate_copy({"mortgageCurrentRate": 6.75}, offer))
        self.assertTrue(build_show_low_rate_copy({"mortgageCurrentRate": 3.1}, offer))
        self.assertFalse(build_show_low_rate_copy({"mortgageCurrentRate": 0}, offer))
        self.assertFalse(build_show_low_rate_copy({"mortgageCurrentRate": 3.1}, {}))


class HybridBookKeysTests(SimpleTestCase):
    def test_unticked_payments_and_balances_are_read_before_the_overwrite(self):
        calc = _book_context()["calculated_data"]["calculatedData"]
        self.assertAlmostEqual(
            calc[BOOK_EXCLUDED_DEBT_PAYMENT], UNTICKED_PAYMENT, places=2
        )
        self.assertAlmostEqual(
            calc[BOOK_EXCLUDED_DEBT_BALANCE], UNTICKED_BALANCE, places=2
        )

    def test_nothing_unticked_reads_zero(self):
        calc = _book_context(hybrid=False)["calculated_data"]["calculatedData"]
        self.assertEqual(calc[BOOK_EXCLUDED_DEBT_PAYMENT], 0)
        self.assertEqual(calc["untickedDebtPayment"], 0)
        self.assertEqual(calc["untickedDebtBalance"], 0)


class CopySourceTests(SimpleTestCase):
    """Fixed text, checked in the template source."""

    def _source(self, name):
        import os

        repo = os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )
        with open(os.path.join(repo, "templates", name), encoding="utf-8") as handle:
            return handle.read()

    def test_pro_tip_is_not_doubled(self):
        for name in ("pdf_book.html", "partials/short_book/term_reduction_page.html"):
            with self.subTest(name=name):
                self.assertNotIn("Pro tip:</span> Pro tip:", self._source(name))

    def test_principal_plus_savings_is_not_called_a_total_payment(self):
        for name in ("pdf_book.html", "partials/short_book/term_reduction_page.html"):
            with self.subTest(name=name):
                source = self._source(name)
                self.assertNotIn("TOTAL<br> MONTHLY <br> PAYMENT", source)
                self.assertIn("MONTHLY TOWARD<br> YOUR <br> BALANCE", source)

    def test_no_template_back_computes_the_tax_line(self):
        for name in (
            "pdf_book.html",
            "partials/short_book/monthly_savings_page.html",
            "one_pagers.html",
            "rebuttals.html",
        ):
            with self.subTest(name=name):
                source = self._source(name)
                self.assertNotIn(
                    "add:total_liability_payment|sub:total_monthly_payment", source
                )
                self.assertNotIn(
                    "totalMonthlySavingsWithTaxes|sub:calculated_data.calculatedData.paymentReduction",
                    source,
                )


class StudentLoansKeptByDefaultTests(SimpleTestCase):
    """EXSTNGIMPL-355 (a). Student rows unticked, the default since PR #233/#235.

    Their $450 reaches the book's current payments with the unticked accounts.
    It is printed as "Student loans you're keeping", not as debt the loan
    doesn't pay off, and with nothing else left over there is no unpaid line.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.context = _book_context(unticked=False, students="kept")
        cls.rendered = {t: render_to_string(t, cls.context) for t in ALL_TEMPLATES}

    def test_kept_student_line_and_no_unpaid_line(self):
        for template in BOOK_TEMPLATES:
            with self.subTest(template=template):
                t = _terms(self.rendered[template])
                self.assertEqual(t["kept_student"], STUDENT_PAYMENT)
                self.assertNotIn("unpaid", t)
                self.assertEqual(t["current"], 6_016 + STUDENT_PAYMENT)
                self.assertEqual(
                    t["current"] - t["goodloan"] - t["kept_student"] + t["tax"],
                    t["total"],
                )
                self.assertIn("Student loans you're keeping", self.rendered[template])
                self.assertNotIn("DOESN’T PAY OFF", self.rendered[template])

    def test_total_is_unchanged_by_kept_student_loans(self):
        self.assertEqual(self.context["savings_equation"]["total"], 2_747)

    def test_copy_does_not_call_it_unpaid_debt(self):
        unpaid = self.context["unpaid_debt"]
        self.assertFalse(unpaid["remains"])
        self.assertEqual(unpaid["kept_student_balance"], STUDENT_BALANCE)
        for template in ("pdf_book.html", "pdf_short_book.html", "rebuttals.html"):
            with self.subTest(template=template):
                html = self.rendered[template]
                self.assertNotIn("stays outside this loan", html)
                self.assertNotIn("still owed", html)
                self.assertIn("Student loans you're keeping: $40,000", html)

    def test_one_pager_carries_the_same_line(self):
        html = self.rendered["one_pagers.html"]
        self.assertIn('<p class="payment-desc">Student loans you\'re keeping</p>', html)
        self.assertNotIn("Payments on debts this loan doesn’t pay off", html)


class StudentLoansOptedInTests(SimpleTestCase):
    """EXSTNGIMPL-355 (b). The rep ticked them: they are in the plan, so there
    is no kept line, and any student balance the loan could not cover is
    ordinary leftover on the unpaid line."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.context = _book_context(unticked=False, students="opted")
        cls.calc = cls.context["calculated_data"]["calculatedData"]
        cls.rendered = {t: render_to_string(t, cls.context) for t in BOOK_TEMPLATES}

    def test_no_kept_line(self):
        self.assertTrue(
            self.context["calculated_data"]["financialData"]["consolidateStudentLoans"]
        )
        self.assertFalse(self.context["unpaid_debt"]["keeps_student_loans"])
        for template in BOOK_TEMPLATES:
            with self.subTest(template=template):
                t = _terms(self.rendered[template])
                self.assertNotIn("kept_student", t)
                self.assertNotIn(
                    "Student loans you're keeping", self.rendered[template]
                )
                self.assertEqual(
                    t.get("unpaid", 0), round(self.calc["leftoverPayment"])
                )
                self.assertEqual(
                    t["current"] - t["goodloan"] - t.get("unpaid", 0) + t["tax"],
                    t["total"],
                )


class StudentLoansKeptPlusLeftoverTests(SimpleTestCase):
    """EXSTNGIMPL-355 (c). Kept student loans and an 80%-cap leftover: both
    lines, six terms, still an exact sum."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.context = _book_context(LEVEL_CONVENTIONAL, unticked=False, students="kept")
        cls.calc = cls.context["calculated_data"]["calculatedData"]
        cls.rendered = {t: render_to_string(t, cls.context) for t in ALL_TEMPLATES}

    def test_both_lines_and_the_sum_holds(self):
        self.assertGreater(self.calc["leftoverPayment"], 0)
        for template in BOOK_TEMPLATES:
            with self.subTest(template=template):
                html = self.rendered[template]
                t = _terms(html)
                self.assertEqual(t["kept_student"], STUDENT_PAYMENT)
                self.assertEqual(t["unpaid"], round(self.calc["leftoverPayment"]))
                self.assertGreaterEqual(t["tax"], 0)
                self.assertEqual(
                    t["current"]
                    - t["goodloan"]
                    - t["kept_student"]
                    - t["unpaid"]
                    + t["tax"],
                    t["total"],
                )
                self.assertIn("monthly-expenses-flex-row--six", html)

    def test_copy_reports_the_non_student_remainder_and_the_kept_loans(self):
        html = self.rendered["pdf_book.html"]
        self.assertIn(
            "${:,} stays outside this loan".format(round(self.calc["leftoverBalance"])),
            html,
        )
        self.assertIn("Student loans you're keeping: $40,000", html)


class KeptStudentUnitTests(SimpleTestCase):
    def test_capped_by_what_is_inside_current_payments(self):
        """The engine leaves kept student loans out of its own current-payment
        total; subtracting them when they are not in `current` would break
        the sum."""
        calc = {
            "totalMonthlyPayment": 6_016.0,
            "newMortgagePaymentGoodLoan": 3_269.0,
            "totalLiabilityPayment": 3_269.0,
            "monthlyTaxSavings": 0.0,
            "totalMonthlySavingsWithTaxes": 2_747.0,
        }
        financial = {
            "consolidateStudentLoans": False,
            "studentLoanPayment": 450,
            "studentLoanBalance": 40_000,
        }
        eq = build_savings_equation(calc, financial)
        self.assertEqual((eq["kept_student_payment"], eq["unpaid_payment"]), (0, 0))
        self.assertEqual(eq["extra_terms"], 0)
        self.assertTrue(build_unpaid_debt(calc, financial)["keeps_student_loans"])

    def test_split_of_the_unticked_gap(self):
        calc = {
            "totalMonthlyPayment": 7_457.0,
            "newMortgagePaymentGoodLoan": 3_269.0,
            "totalLiabilityPayment": 3_269.0,
            "monthlyTaxSavings": 0.0,
            "totalMonthlySavingsWithTaxes": 2_747.0,
            BOOK_EXCLUDED_DEBT_PAYMENT: 1_441.0,
        }
        financial = {"consolidateStudentLoans": False, "studentLoanPayment": 450}
        eq = build_savings_equation(calc, financial)
        self.assertEqual((eq["kept_student_payment"], eq["unpaid_payment"]), (450, 991))
        self.assertEqual(eq["extra_terms"], 2)
        financial["consolidateStudentLoans"] = True
        eq = build_savings_equation(calc, financial)
        self.assertEqual((eq["kept_student_payment"], eq["unpaid_payment"]), (0, 1_441))
