"""Total Mortgage = first mortgage + HELOC / second mortgage.

The profile's totals table labelled the FIRST mortgage "Total Mortgage", and
nothing showed first + HELOC / second, though Total With Mortgage counts both.
The client PDF's Debts block made the same omission with consequences: its
"Current Mortgage Balance" was the first mortgage alone, and the figure beside
the new loan (new loan - current debt) left the HELOC out. A client with a
$73,147 HELOC read $117,677 there instead of $44,530.

totalMortgageBalance / totalMortgagePayment are the engine's own mortgage side
of totalCurrentBalance (first + second + HELOC, an unknown HELOC as zero), so
every figure reading them agrees with Total With Mortgage.
"""

from decimal import Decimal

from django.db.models.signals import post_save
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase

from sales_app import provenance
from sales_app.figures import with_display
from sales_app.models import FinancialStatus, Users
from sales_app.signals import financial_status_refresh_cached_savings
from sales_app.views import get_user_financial_data


class Blank(dict):
    """Zero for any key not set (see test_heloc_row_display)."""

    def __missing__(self, key):
        if hasattr(dict, key):
            raise KeyError(key)
        return 0


# The client in the report: first 396,902 / 3,030, HELOC + second 73,147 / 1,045.
FD = dict(
    mortgageOverallBalance=396902.0,
    mortgageMonthlyPayment=3030.0,
    helocSecondMortgageBalance=73147.0,
    helocSecondMortgageMonthlyPayment=1045.0,
)
# planNonMortgageBalance: the ticked (paid-off) part of nonMortgageBalance,
# which the PDF's debts block compares with the new loan. Nothing unticked here.
CD = dict(
    nonMortgageBalance=129120.0,
    planNonMortgageBalance=129120.0,
    totalMortgageBalance=470049.0,
    totalMortgagePayment=4075.0,
    totalCurrentBalance=599169.0,
    totalMonthlyPayment=7203.0,
    newLoanAmountGoodLoan=643699.24,
)


def render(template, level=1):
    financial_data = Blank(FD)
    return render_to_string(
        template,
        {
            "user": Blank(user_id=1, first_name="ADA", last_name="LOVELACE"),
            "client_level": level,
            "calculated_data": with_display(
                {
                    "calculatedData": Blank(CD),
                    "financialData": financial_data,
                    "userData": Blank(),
                }
            ),
            "provenance": provenance.map_for(financial_data),
        },
    )


def row(html, label):
    start = (
        html.index(f"<td>{label}</td>")
        if f"<td>{label}</td>" in html
        else html.index(f'<td class="detail-item-title">{label}</td>')
    )
    return html[start : html.index("</tr>", start)]


class TestProfileTotalsTable(SimpleTestCase):
    def setUp(self):
        self.html = render("user_detail.html")

    def test_first_mortgage_is_labelled_first(self):
        self.assertIn("$396,902", row(self.html, "First Mortgage"))
        self.assertIn("$3,030", row(self.html, "First Mortgage"))

    def test_total_mortgage_is_first_plus_heloc_second(self):
        r = row(self.html, "Total Mortgage")
        self.assertIn("$470,049", r)
        self.assertIn("$4,075", r)

    def test_rows_read_first_heloc_total_then_with_mortgage(self):
        order = [
            self.html.index(x)
            for x in (
                "<td>First Mortgage</td>",
                "<td>Total HELOC / Second Mortgage</td>",
                '<td class="detail-item-title">Total Mortgage</td>',
                '<td class="detail-item-title">Total With Mortgage</td>',
            )
        ]
        self.assertEqual(order, sorted(order))

    def test_dscr_shows_one_total_mortgage_row(self):
        html = render("user_detail.html", level=5)
        self.assertEqual(html.count(">Total Mortgage</td>"), 1)
        self.assertIn("$470,049", row(html, "Total Mortgage"))


class TestPdfDebtsBlock(SimpleTestCase):
    def setUp(self):
        self.html = render("pdf.component.html")

    def test_current_mortgage_balance_is_the_total_mortgage(self):
        start = self.html.index("Current Mortgage Balance")
        self.assertIn("$470,049", self.html[start : self.html.index("</tr>", start)])

    def test_difference_counts_the_heloc(self):
        # new loan 643,699 - (129,120 + 470,049) = 44,530, not 117,677
        # (whole dollars, from the rounded terms the block prints).
        self.assertIn("$44,530", self.html)
        self.assertNotIn("$117,677", self.html)


class TestPdfPaymentsBlock(SimpleTestCase):
    """Mortgage = first + HELOC / second payment; Consumer Debt = the rest.

    Before, the HELOC's $1,045 sat under Consumer Debt ($4,173) and Mortgage
    showed the first mortgage alone ($3,030).
    """

    def setUp(self):
        self.html = render("pdf.component.html")

    def section(self, label):
        start = self.html.index(label)
        return self.html[start : self.html.index("</tr>", start)]

    def test_mortgage_payment_includes_the_heloc(self):
        self.assertIn("$4,075", self.section('content__title--blue">Mortgage<'))

    def test_consumer_debt_excludes_it(self):
        row = self.section('content__title--blue">Consumer Debt<')
        self.assertIn("$3,128", row)
        self.assertNotIn("$4,173", row)


class TestEngineExposesTheTotal(TestCase):
    databases = ["default", "for_auth"]
    USER_ID = 930001

    def setUp(self):
        Users.objects.create(
            user_id=self.USER_ID,
            first_name="T",
            last_name="M",
            zip_code="07001",
            fico=720,
        )
        post_save.disconnect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )
        try:
            FinancialStatus.objects.create(
                user_id=self.USER_ID,
                created_at="2026-06-03",
                level=1,
                new_term_with_goodloan=360,
                home_market_value=Decimal("700000"),
                home_market_value_source="manual",
                mortgage_overall_balance=Decimal("250000"),
                mortgage_highest_balance=Decimal("250000"),
                mortgage_monthly_payment=Decimal("1800"),
                mortgage_current_rate=Decimal("4.00"),
                mortgage_term_length=360,
                resolving_debt=Decimal("20000"),
                resolving_debt_monthly_payment=Decimal("600"),
                bankcard_balance=Decimal("20000"),
                installment_debt=Decimal("10000"),
                installment_debt_wo_student_loan=Decimal("10000"),
                installment_estimated_monthly_payment=Decimal("300"),
                second_mortgage_balance=Decimal("25000"),
                second_mortgage_monthly_payment=Decimal("250"),
                heloc_balance=Decimal("50000"),
                heloc_payment=Decimal("400"),
                monthly_payment=Decimal("3350"),
                all_balances=Decimal("355000"),
                current_balances=Decimal("355000"),
            )
        finally:
            post_save.connect(
                financial_status_refresh_cached_savings, sender=FinancialStatus
            )

    def test_total_mortgage_is_first_plus_second_plus_heloc(self):
        cd = get_user_financial_data(self.USER_ID)["calculated_data"]["calculatedData"]
        self.assertAlmostEqual(cd["totalMortgageBalance"], 325000.0, places=2)
        self.assertAlmostEqual(cd["totalMortgagePayment"], 2450.0, places=2)
        self.assertAlmostEqual(
            cd["totalCurrentBalance"],
            cd["nonMortgageBalance"] + cd["totalMortgageBalance"],
            places=2,
        )
