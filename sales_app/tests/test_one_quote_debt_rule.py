"""One quote on every surface, under the debt rule (Salvador, 2026-10-21):

    "THE TICKED DEBTS ARE DEBTS TO BE PAID OFF, THE UNTICKED IS LEFT OVER DEBT
     TO BE INCLUDED IN THE DTI."

Before this, only the book read the hybrid result (current state over all
debts, the plan over the ticked ones). The client page, letters, one-pagers,
emails, mailers and the client list read the ticked run alone, so a client with
unticked accounts was shown one current payment on the book and another
everywhere else, and the DTI backed income out of the ticked payments only.

The fixture is client 365707 from test_ssp_figures_396, rebuilt through the
real engine: $991/mo and $55,600 of unticked debt, and a bureau DTI of 35%.
Only the database reads are replaced.
"""

import re
from contextlib import contextmanager
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, override_settings

from sales_app import figures, views
from sales_app.client_types import LEVEL_FHA
from sales_app.management.commands import prep_bonzo
from sales_app.services import (
    UserFinancialStatus,
    estimated_annual_income,
    new_debt_to_income,
)
from sales_app.tests.test_leftover_payment_by_product import _mocked_db
from sales_app.tests.test_ssp_figures_396 import (
    UNTICKED_BALANCE,
    UNTICKED_PAYMENT,
    USER_ID,
    _her_file,
)
from sales_app.utils.pdf_utils import prepare_book_context

BUREAU_DTI = 35.0

# The figures every surface must print identically.
FIGURES = (
    "totalMonthlyPayment",
    "newTotalMonthlyPayment",
    "untickedDebtPayment",
    "totalLeftoverPayment",
    "paymentReduction",
    "totalMonthlySavingsWithTaxes",
    "estimatedAnnualSalary",
    "goodloanDebtToIncome",
)


def _engine(data, **engine_kwargs):
    """The real engine, with the bureau's DTI on file (FinancialMetrics)."""
    with _mocked_db(), patch("sales_app.services.FinancialMetrics") as metrics, patch(
        "sales_app.services.get_base_rate", return_value=0.0625
    ), patch(
        "sales_app.services.soft_pull_categories_present", return_value=set()
    ), override_settings(
        FHA_CASHOUT_LTV_CAP_ENABLED=False
    ):
        metrics.objects.filter.return_value.values_list.return_value.order_by.return_value = [
            (1, 6, 0.4, BUREAU_DTI, 0, 0)
        ]
        return UserFinancialStatus(data, **engine_kwargs).to_dict()


def _runs(unticked=True, **engine_kwargs):
    ticked = _engine(_her_file(LEVEL_FHA), **engine_kwargs)
    if not unticked:
        return ticked, None
    full = _engine(
        _her_file(
            LEVEL_FHA,
            unticked_balance=UNTICKED_BALANCE,
            unticked_payment=UNTICKED_PAYMENT,
        ),
        **engine_kwargs,
    )
    return ticked, full


def _user():
    return SimpleNamespace(
        user_id=USER_ID,
        first_name="Sample",
        last_name="Client",
        address="1 Test St",
        city="Testville",
        state="MD",
        zip_code="20745",
        birth_date="197001",
        phone_number="",
    )


def _financial_status():
    return SimpleNamespace(
        financial_status_id=1,
        user_id=USER_ID,
        requested_cash_out=None,
        level=LEVEL_FHA,
        mortgage_overall_balance=212_000,
        mortgage_monthly_payment=2_012,
        purchase_date="2016-08-01",
        purchase_price=None,
        original_loan_amount=None,
        disability_verified=None,
        campaign=None,
    )


@contextmanager
def _client(unticked=True, **engine_kwargs):
    """Every database read get_user_financial_data makes, answered."""
    ticked, full = _runs(unticked, **engine_kwargs)
    user, financial_status = _user(), _financial_status()

    def engine(_user, _fs, *, unticked_totals=None, **_kwargs):
        return full if unticked_totals else ticked

    credentials = {
        "username_database": "sampleclient",
        "has_cognito_account": True,
    }
    with patch.object(
        views,
        "_ticked_financial_result",
        side_effect=lambda _uid: {
            "user": user,
            "financial_status": financial_status,
            "calculated_data": ticked,
        },
    ), patch.object(views, "_engine_calculated_data", side_effect=engine), patch.object(
        views,
        "get_soft_pull_unchecked_totals",
        return_value=(
            {"monthly_payment": Decimal(UNTICKED_PAYMENT)} if unticked else {}
        ),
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
        yield SimpleNamespace(
            ticked=ticked, full=full, user=user, financial_status=financial_status
        )


def _figures(calculated):
    return {key: calculated.get(key) for key in FIGURES}


def _portal():
    # user_detail renders get_user_financial_data(user_id) as it comes back.
    return views.get_user_financial_data(USER_ID)["calculated_data"]["calculatedData"]


def _book():
    return prepare_book_context(
        USER_ID,
        views.get_user_financial_data_for_book,
        for_pdf_book=True,
        surface="book",
    )["calculated_data"]["calculatedData"]


def _letter():
    return prepare_book_context(
        USER_ID, views.get_user_financial_data, surface="one_pagers"
    )["calculated_data"]["calculatedData"]


def _email():
    return _email_context()["calculated_data"]["calculatedData"]


def _email_context():
    """The real email view; the context it hands the template, captured."""
    captured = {}

    def render(template_name=None, context=None, **_kwargs):
        captured.update(context)
        return ""

    request = RequestFactory().get(f"/email/{USER_ID}")
    request.user = MagicMock(is_authenticated=True)
    request.user.get_full_name.return_value = "Sam Rep"
    with patch.object(views, "render_to_string", side_effect=render), patch.object(
        views.input_requirements, "require"
    ):
        views.generate_email_view(request, USER_ID)
    return captured


def _mailer_row():
    """prep_bonzo's CSV row, read back into calculatedData keys."""
    no_blockers = MagicMock()
    no_blockers.blockers_for.return_value = []
    with patch.object(
        prep_bonzo, "report_for_context", return_value=no_blockers
    ), patch.object(
        prep_bonzo,
        "generate_credentials",
        return_value={"username_database": "x", "has_cognito_account": True},
    ):
        row = prep_bonzo.process_one_user(str(USER_ID))
    prefix = "calculated_data_calculatedData_"
    return {k[len(prefix) :]: v for k, v in row.items() if k.startswith(prefix)}


def _client_list(env):
    return views.get_user_financial_data_from_objects(
        env.user,
        env.financial_status,
        use_cache=False,
        unticked_totals={"monthly_payment": Decimal(UNTICKED_PAYMENT)},
    )["calculated_data"]["calculatedData"]


class EverySurfacePrintsTheSameQuoteTests(SimpleTestCase):
    def test_portal_book_letter_email_mailer_and_client_list_agree(self):
        with _client() as env:
            portal = _figures(_portal())
            surfaces = {
                "book": _figures(_book()),
                "letter": _figures(_letter()),
                "email": _figures(_email()),
                "mailer": _figures(_mailer_row()),
                "client list": _figures(_client_list(env)),
            }
        for name, printed in surfaces.items():
            with self.subTest(surface=name):
                self.assertEqual(printed, portal)

    def test_the_figures_follow_the_rule(self):
        """Current over all debts; the unticked accounts a leftover line."""
        with _client() as env:
            calc = _portal()
        ticked = env.ticked["calculatedData"]
        self.assertAlmostEqual(
            calc["totalMonthlyPayment"],
            ticked["totalMonthlyPayment"] + UNTICKED_PAYMENT,
            places=2,
        )
        self.assertAlmostEqual(calc["untickedDebtPayment"], UNTICKED_PAYMENT, places=2)
        self.assertAlmostEqual(calc["untickedDebtBalance"], UNTICKED_BALANCE, places=2)
        self.assertAlmostEqual(
            calc["newTotalMonthlyPayment"],
            ticked["newTotalPaymentGoodLoan"] + UNTICKED_PAYMENT,
            places=2,
        )
        self.assertAlmostEqual(
            calc["totalLeftoverPayment"],
            max(ticked["leftoverPayment"], 0) + UNTICKED_PAYMENT,
            places=2,
        )
        # The book's original key names still read the same figures.
        self.assertEqual(calc["bookExcludedDebtPayment"], calc["untickedDebtPayment"])
        self.assertEqual(calc["bookExcludedDebtBalance"], calc["untickedDebtBalance"])
        # The debt the plan pays off keeps its ticked figures for the copy that
        # says "you are paying off".
        self.assertEqual(calc["planNonMortgageBalance"], ticked["nonMortgageBalance"])

    def test_nothing_unticked_changes_nothing(self):
        """No unticked account: no second engine run, and every figure is the
        ticked run's own."""
        with _client(unticked=False) as env:
            calc = _portal()
            self.assertEqual(views._engine_calculated_data.call_count, 0)
        ticked = env.ticked["calculatedData"]
        for key in (
            "totalMonthlyPayment",
            "paymentReduction",
            "totalMonthlySavingsWithTaxes",
            "estimatedAnnualSalary",
            "goodloanDebtToIncome",
        ):
            with self.subTest(key=key):
                self.assertEqual(calc[key], ticked[key])
        self.assertEqual(calc["untickedDebtPayment"], 0)
        self.assertEqual(
            calc["newTotalMonthlyPayment"], ticked["newTotalPaymentGoodLoan"]
        )


class SavingsDoNotMoveTests(SimpleTestCase):
    def test_saving_is_the_ticked_runs(self):
        """The unticked payments are in today's total and the new total alike,
        so they cancel: the saving every surface printed before (the ticked
        run's, and the book's hybrid) is unchanged."""
        with _client() as env:
            calc = _portal()
        ticked = env.ticked["calculatedData"]
        self.assertEqual(
            calc["totalMonthlySavingsWithTaxes"], ticked["totalMonthlySavingsWithTaxes"]
        )
        self.assertEqual(calc["paymentReduction"], ticked["paymentReduction"])
        # Pinned to the rate-sheet LLPA pricing (#567); re-pin when the sheets refresh.
        self.assertEqual(round(calc["totalMonthlySavingsWithTaxes"]), 2_875)

    def test_current_minus_new_total_is_the_reduction(self):
        with _client():
            calc = _portal()
        self.assertAlmostEqual(
            calc["totalMonthlyPayment"] - calc["newTotalMonthlyPayment"],
            calc["paymentReduction"],
            places=2,
        )

    def test_the_cached_saving_skips_the_unticked_run_and_agrees(self):
        """compute_cached_monthly_savings_decimal runs on every save, so it
        leaves the unticked accounts out -- and must still match."""
        with _client() as env:
            canonical = _portal()["totalMonthlySavingsWithTaxes"]
            cached = views.compute_cached_monthly_savings_decimal(
                env.user, env.financial_status
            )
        self.assertEqual(cached, Decimal(str(canonical)))


class DebtToIncomeTests(SimpleTestCase):
    def test_income_is_backed_out_of_all_debts(self):
        with _client() as env:
            calc = _portal()
        all_debts = env.full["calculatedData"]["totalMonthlyPayment"]
        self.assertAlmostEqual(
            calc["estimatedAnnualSalary"], all_debts * 100 / BUREAU_DTI * 12, places=2
        )
        ticked_income = env.ticked["calculatedData"]["estimatedAnnualSalary"]
        self.assertGreater(calc["estimatedAnnualSalary"], ticked_income)

    def test_new_dti_counts_every_payment_left_after_closing(self):
        with _client():
            calc = _portal()
        monthly_income = calc["estimatedAnnualSalary"] / 12
        self.assertAlmostEqual(
            calc["goodloanDebtToIncome"],
            calc["newTotalMonthlyPayment"] / monthly_income * 100,
            places=6,
        )

    def test_dti_by_hand(self):
        """$7,007 today at a 35% DTI is $20,020/mo of income. After closing
        $3,269 + $991 unticked = $4,260/mo, a 21.28% DTI."""
        income = estimated_annual_income(35, 7_007)
        self.assertAlmostEqual(income, 240_240, places=6)
        self.assertAlmostEqual(new_debt_to_income(income, 4_260), 21.2787, places=4)

    def test_unknowns_stay_unknown(self):
        self.assertIsNone(estimated_annual_income(None, 7_007))
        self.assertIsNone(estimated_annual_income(0, 7_007))
        self.assertIsNone(estimated_annual_income(35, 0))
        self.assertIsNone(new_debt_to_income(None, 4_260))
        self.assertIsNone(new_debt_to_income(240_240, None))

    def test_an_unavailable_quote_has_no_new_dti(self):
        included = {
            "userData": {},
            "financialData": {},
            "calculatedData": {
                "totalMonthlyPayment": 6_016,
                "estimatedAnnualSalary": 1,
                "newTotalPaymentGoodLoan": None,
                "goodloanDebtToIncome": None,
            },
        }
        calc = views._merge_current_state(included, None)["calculatedData"]
        self.assertIsNone(calc["newTotalMonthlyPayment"])
        self.assertIsNone(calc["goodloanDebtToIncome"])


class AllDebtsRunCameOutLowerTests(SimpleTestCase):
    """The engine re-derives some payments from balances, so adding the
    unticked accounts can, rarely, LOWER its total. Today's payment is then the
    ticked total plus a $0 unticked line, never less than the ticked total, so
    current - new still equals the reduction."""

    def test_current_never_drops_below_the_ticked_total(self):
        def run(total, balance):
            return {
                "userData": {},
                "financialData": {"mortgageMonthlyPayment": 2_000},
                "calculatedData": {
                    "totalMonthlyPayment": total,
                    "totalCurrentBalance": balance,
                    "newTotalPaymentGoodLoan": 3_000,
                    "paymentReduction": total - 3_000,
                    "leftoverPayment": 0,
                    "leftoverBalance": 0,
                    "debtToIncome": 40,
                },
            }

        calc = views._merge_current_state(run(5_000, 300_000), run(4_600, 310_000))[
            "calculatedData"
        ]
        self.assertEqual(calc["untickedDebtPayment"], 0)
        self.assertEqual(calc["totalMonthlyPayment"], 5_000)
        self.assertEqual(calc["totalCurrentBalance"], 310_000)
        self.assertEqual(
            calc["totalMonthlyPayment"] - calc["newTotalMonthlyPayment"],
            calc["paymentReduction"],
        )
        self.assertAlmostEqual(calc["estimatedAnnualSalary"], 5_000 * 100 / 40 * 12)


class UntickedTotalsTests(SimpleTestCase):
    def _row(self, category, balance, payment, ticked=False, ownership="personal"):
        return SimpleNamespace(
            category=category,
            balance_amount=Decimal(balance),
            payment_amount=Decimal(payment),
            flag_for_including=ticked,
            ownership=ownership,
            user_id=USER_ID,
            user_fin_id=1,
        )

    def test_ticked_rows_are_skipped(self):
        totals = views.unchecked_totals_from_entries(
            [
                self._row("revolving", 1_000, 50),
                self._row("revolving", 9_000, 450, ticked=True),
            ]
        )
        self.assertEqual(totals["monthly_payment"], Decimal(50))
        self.assertEqual(totals["resolving_debt"], Decimal(1_000))

    def test_bulk_matches_one_by_one(self):
        rows = [self._row("auto_loan", 20_000, 400)]
        with patch.object(views.SoftPullEntry.objects, "filter", return_value=rows):
            bulk = views.get_soft_pull_unchecked_totals_bulk([(USER_ID, 1), (7, None)])
        self.assertEqual(bulk[(USER_ID, 1)], views.unchecked_totals_from_entries(rows))
        self.assertFalse(views._has_unticked(bulk[(7, None)]))

    def test_the_cache_key_moves_when_a_row_is_ticked(self):
        self.assertEqual(views._unticked_cache_tag({}), "0")
        self.assertEqual(
            views._unticked_cache_tag({"monthly_payment": Decimal(0)}), "0"
        )
        self.assertNotEqual(
            views._unticked_cache_tag({"monthly_payment": Decimal(50)}),
            views._unticked_cache_tag({"monthly_payment": Decimal(60)}),
        )


class _Blank(dict):
    """Zero for any key a template asks for and the fixture lacks."""

    def __missing__(self, key):
        if hasattr(dict, key):
            raise KeyError(key)
        return 0


TEMPLATES = {
    "book": "pdf_book.html",
    "short_book": "pdf_short_book.html",
    "rebuttals": "rebuttals.html",
}


def _printed(surface):
    """(context, html) for a printed surface, from the canonical result."""
    context = prepare_book_context(
        USER_ID,
        views.get_user_financial_data,
        for_pdf_book=surface != "rebuttals",
        surface=surface,
    )
    context.update(client_level=LEVEL_FHA, qr_image_base64="", current_age=56)
    return context, render_to_string(TEMPLATES[surface], context)


def _client_page(calc, financial):
    return render_to_string(
        "user_detail.html",
        {
            "user": _Blank(user_id=USER_ID, first_name="SAMPLE", last_name="CLIENT"),
            "client_level": LEVEL_FHA,
            "calculated_data": figures.with_display(
                {
                    "calculatedData": _Blank(calc),
                    "financialData": _Blank(financial),
                    "userData": _Blank(),
                }
            ),
            "provenance": {},
        },
    )


class NonMortgagePaymentIsTodaysTests(SimpleTestCase):
    """totalNonMortgagePayment is current state, so all debts; the ticked
    figure stays as planNonMortgagePayment."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with _client() as env:
            cls.env = env
            cls.calc = _portal()
            cls.financial = views.get_user_financial_data(USER_ID)["calculated_data"][
                "financialData"
            ]
            cls.book_context, cls.book = _printed("book")
            _, cls.rebuttals = _printed("rebuttals")
        cls.page = _client_page(cls.calc, cls.financial)

    def test_all_debts_and_the_plan_figure(self):
        ticked = self.env.ticked["calculatedData"]["totalNonMortgagePayment"]
        # The fixture's unticked accounts are revolving: non-mortgage debt.
        self.assertAlmostEqual(
            self.calc["totalNonMortgagePayment"], ticked + UNTICKED_PAYMENT, places=2
        )
        self.assertEqual(self.calc["planNonMortgagePayment"], ticked)

    def test_client_page_book_and_rebuttals_agree(self):
        payment = self.calc["totalNonMortgagePayment"]
        self.assertIn(f"${figures.money(payment):,}", self.page)
        self.assertIn(f"${figures.money(payment):,}", self.book)
        share = figures.percent(payment / self.calc["totalMonthlyPayment"] * 100)
        found = re.search(r"payment is <span>([\d.]+)%</span>", self.rebuttals)
        self.assertEqual(found.group(1), str(share))

    def test_the_share_is_all_debts_over_all_debts(self):
        """Numerator and denominator are both today's totals; the ticked
        payment over the all-debts total is the mix this removes."""
        mixed = figures.percent(
            self.calc["planNonMortgagePayment"] / self.calc["totalMonthlyPayment"] * 100
        )
        found = re.search(r"payment is <span>([\d.]+)%</span>", self.rebuttals)
        self.assertNotEqual(found.group(1), str(mixed))


class AfterCardNamesTheKeptDebtsTests(SimpleTestCase):
    def test_kept_debts_are_named_beside_the_new_payment(self):
        with _client():
            context, book = _printed("book")
            _, rebuttals = _printed("rebuttals")
        eq = context["savings_equation"]
        self.assertEqual(eq["kept_payment"], 991)
        expected = (
            f"One payment of ${eq['goodloan_payment']:,}/mo, plus $991/mo on the "
            "debts you keep"
        )
        for name, html in (("book", book), ("rebuttals", rebuttals)):
            with self.subTest(surface=name):
                self.assertIn(expected, html)
                self.assertNotIn("One payment =", html)
                self.assertNotIn("fully paid off home + no debt", html)

    def test_unchanged_when_nothing_is_left_over(self):
        with _client(unticked=False):
            context, book = _printed("book")
        self.assertEqual(context["savings_equation"]["kept_payment"], 0)
        self.assertIn("One payment =", book)
        self.assertIn("fully paid off home + no debt", book)
        self.assertNotIn("on the debts you keep", book)


ONE_PAYMENT_BADGES = (
    '<span class="item-title-bold">One payment</span>',
    '<p class="laurel-title">One payment</p>',
)


class OnePaymentBadgesTests(SimpleTestCase):
    """The "One payment" badges follow the After card: when the plan leaves
    debts, the new loan is one payment among others."""

    def _rendered(self, unticked):
        with _client(unticked=unticked):
            return {surface: _printed(surface)[1] for surface in TEMPLATES}

    def test_kept_debts_make_it_one_loan_payment(self):
        for surface, html in self._rendered(unticked=True).items():
            with self.subTest(surface=surface):
                self.assertIn("One loan payment", html)
                for badge in ONE_PAYMENT_BADGES:
                    self.assertNotIn(badge, html)

    def test_unchanged_when_nothing_is_left_over(self):
        for surface, html in self._rendered(unticked=False).items():
            with self.subTest(surface=surface):
                self.assertNotIn("One loan payment", html)
                self.assertIn(ONE_PAYMENT_BADGES[0], html)


HELOC_PAYMENT = 400
INSURANCE_ANNUAL = 1_500  # _her_file's; paid outside escrow below


class PlanPayoffPaymentTests(SimpleTestCase):
    """The email recap's "paying about $Y monthly": the payments on the debts
    the plan pays off. A ticked HELOC is paid off, so it is in; insurance paid
    outside escrow is not a debt, so it is out; the first mortgage is the loan
    being refinanced."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with _client(
            unticked=False,
            heloc_balance=40_000,
            heloc_payment=HELOC_PAYMENT,
            insurance_escrowed="no",
        ) as env:
            cls.env = env
            cls.context = _email_context()
        cls.calc = cls.context["calculated_data"]["calculatedData"]
        cls.financial = cls.context["calculated_data"]["financialData"]
        cls.html = render_to_string("email_template.html", cls.context)

    def test_the_fixture_has_all_three(self):
        self.assertAlmostEqual(
            self.financial["insuranceAddedToCurrentPayment"], INSURANCE_ANNUAL / 12
        )
        self.assertEqual(self.financial["helocMonthlyPayment"], HELOC_PAYMENT)
        self.assertGreater(self.financial["revolvingDebtMonthlyPayment"], 0)

    def test_card_and_heloc_in_first_mortgage_and_insurance_out(self):
        self.assertAlmostEqual(
            self.calc["planPayoffPayment"],
            self.calc["planNonMortgagePayment"] + HELOC_PAYMENT,
            places=2,
        )
        self.assertAlmostEqual(
            self.calc["planPayoffPayment"],
            self.calc["totalMonthlyPayment"]
            - self.financial["mortgageMonthlyPayment"]
            - INSURANCE_ANNUAL / 12,
            places=2,
        )

    def test_the_email_and_the_dscr_figure_print_it(self):
        payoff = self.calc["planPayoffPayment"]
        text = re.sub(r"<[^>]+>", "", self.html)  # the figure sits in its hook
        self.assertIn(f"paying about ${payoff:,.0f} monthly for", text)
        self.assertEqual(views._monthly_non_mortgage_payment(self.context), payoff)
