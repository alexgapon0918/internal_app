"""Title first on the HELOC row (Salvador, 2026-10-26).

A HELOC the engine derives from the bureau totals (the home-equity balance in
all_balances, the nmh residual) is shown as a second lien only when the title
records an open one. Without, it stays in every figure -- total debt, the
payoff, priced at the HELOC rate -- but the row reads "Unverified home-equity
debt" with a flag for the rep. Clients with no title record are unchanged.

Fixture: the BASE client of test_title_heloc_split with $60,000 of bureau home
equity (all_balances over mortgage + revolving).
"""

from decimal import Decimal

from django.db.models.signals import post_save
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from sales_app import provenance, views
from sales_app.figures import with_display
from sales_app.models import FinancialStatus, PropertyRecord, Users
from sales_app.signals import financial_status_refresh_cached_savings
from sales_app.tests.test_heloc_row_display import Blank
from sales_app.tests.test_title_heloc_split import BASE

FIRST = {
    "loanTypeCode": "VA",
    "amount": 260000,
    "position": "First",
    "documentDate": "2020-08-01T00:00:00.000Z",
    "lenderName": "Lender",
}
LINE = {
    "loanTypeCode": "LOC",
    "amount": 75000,
    "position": "Second",
    "documentDate": "2023-05-01T00:00:00.000Z",
    "lenderName": "Navy Fcu",
}


class DerivedHelocAgainstTheTitle(TestCase):
    databases = ["default", "for_auth"]
    USER_ID = 930031

    def setUp(self):
        Users.objects.create(
            user_id=self.USER_ID,
            first_name="TEST",
            last_name="EQUITY",
            address="7 EQUITY LN",
            city="ORLANDO",
            state="FL",
            zip_code="32819",
            fico=740,
        )
        post_save.disconnect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )
        try:
            FinancialStatus.objects.create(
                user_id=self.USER_ID,
                **dict(
                    BASE,
                    all_balances=Decimal("461977"),
                    current_balances=Decimal("461977"),
                ),
            )
        finally:
            post_save.connect(
                financial_status_refresh_cached_savings, sender=FinancialStatus
            )

    def title(self, *liens):
        PropertyRecord.objects.update_or_create(
            user_id=self.USER_ID,
            defaults=dict(
                address_used="7 EQUITY LN, ORLANDO FL 32819",
                outcome=PropertyRecord.Outcome.HIT,
                payload={"data": {"currentMortgages": list(liens)}},
                name_confirmed=True,
                fetched_at=timezone.now(),
            ),
        )

    def calc(self):
        return views.get_user_financial_data(self.USER_ID)["calculated_data"]

    def test_no_second_lien_on_the_title_makes_it_unverified_and_changes_no_figure(
        self,
    ):
        without_title = self.calc()
        self.title(FIRST)
        with_title = self.calc()
        fd = with_title["financialData"]
        self.assertEqual(fd["helocSource"], "all_balances")
        self.assertTrue(fd["helocUnverified"])
        self.assertAlmostEqual(fd["unverifiedHomeEquityBalance"], 60000, places=2)
        self.assertAlmostEqual(fd["confirmedSecondLienBalance"], 0, places=2)
        self.assertEqual(with_title["calculatedData"], without_title["calculatedData"])
        self.assertEqual(
            fd["helocSecondMortgageBalance"],
            without_title["financialData"]["helocSecondMortgageBalance"],
        )

    def test_a_line_on_the_title_confirms_it(self):
        self.title(FIRST, LINE)
        fd = self.calc()["financialData"]
        self.assertFalse(fd["helocUnverified"])
        self.assertAlmostEqual(fd["confirmedSecondLienBalance"], 60000, places=2)

    def test_without_a_title_record_nothing_changes(self):
        fd = self.calc()["financialData"]
        self.assertFalse(fd["helocUnverified"])
        self.assertEqual(fd["unverifiedHomeEquityBalance"], 0.0)


def render(financial_data):
    return render_to_string(
        "user_detail.html",
        {
            "user": Blank(user_id=930031, first_name="ADA", last_name="LOVELACE"),
            "client_level": 1,
            "calculated_data": with_display(
                {
                    "calculatedData": Blank(),
                    "financialData": financial_data,
                    "userData": Blank(),
                }
            ),
            "provenance": provenance.map_for(financial_data),
        },
    )


def row(html, label):
    start = html.index(label)
    return html[start : html.index("</tr>", start)]


class TheRows(SimpleTestCase):
    def test_an_unverified_heloc_gets_its_own_flagged_row(self):
        html = render(
            Blank(
                helocUnverified=True,
                helocSecondMortgageBalance=60000.0,
                helocSecondMortgageMonthlyPayment=528.0,
                confirmedSecondLienBalance=0.0,
                confirmedSecondLienMonthlyPayment=0.0,
                unverifiedHomeEquityBalance=60000.0,
                unverifiedHomeEquityMonthlyPayment=528.0,
            )
        )
        self.assertIn("$0", row(html, "Total HELOC / Second Mortgage"))
        unverified = row(html, "Unverified home-equity debt")
        self.assertIn("$60,000", unverified)
        self.assertIn('data-flag="helocUnverified"', unverified)

    def test_a_confirmed_heloc_renders_as_before(self):
        html = render(
            Blank(
                helocUnverified=False,
                helocSecondMortgageBalance=60000.0,
                helocSecondMortgageMonthlyPayment=528.0,
            )
        )
        self.assertIn("$60,000", row(html, "Total HELOC / Second Mortgage"))
        self.assertNotIn("Unverified home-equity debt", html)
