"""A HELOC the title records but the bureau folds into the mortgage total.

Shaped on a real file (VA first, Carlsbad CA; title: a $215,000 Financial
Partners CU credit line recorded 2022-07-06 behind the VA first):

    mortgage total  901,153 / 4,470 a month   (SUM of the mortgage trades)
    highest trade   700,584                   (the VA first)
    revolving         4,765                   (under TITLE_HELOC_MIN: not there)

The 200,569 gap is the drawn line. It showed as First Mortgage, priced at the
first's 2.5%, with the HELOC row at $0.
"""

import datetime
from decimal import Decimal

from django.db.models.signals import post_save
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from sales_app import views
from sales_app.models import FinancialStatus, PropertyRecord, SoftPullEntry, Users
from sales_app.services import heloc_in_mortgage_total, resolve_heloc_totals_with_source
from sales_app.title_second_mortgage import title_junior_line
from sales_app.signals import financial_status_refresh_cached_savings
from sales_app.tests.test_title_heloc_split import BASE

GAP = 901153 - 700584  # 200,569


def line(code="LOC", amount=215000, position="Second", signed="2022-06-29"):
    return {
        "loanTypeCode": code,
        "amount": amount,
        "position": position,
        "documentDate": f"{signed}T00:00:00.000Z",
        "lenderName": "Financial Partners Cu",
    }


FIRST_LIEN = line("VA", 803982, "First", "2020-10-14")


def title(*entries):
    return {"data": {"currentMortgages": list(entries)}}


class TheSplit(SimpleTestCase):
    def test_the_gap_over_the_first_is_the_heloc(self):
        balance, payment = heloc_in_mortgage_total(901153, 700584, 4470, None, 215000)
        self.assertEqual(balance, GAP)
        self.assertAlmostEqual(payment, 0.0088 * GAP, places=4)

    def test_its_payment_is_the_payment_gap_when_the_first_payment_is_known(self):
        # 4,470 - 3,100 = 1,370 for the whole gap; the line takes 150k / 200,569 of it.
        balance, payment = heloc_in_mortgage_total(901153, 700584, 4470, 3100, 150000)
        self.assertEqual(balance, 150000.0)
        self.assertAlmostEqual(payment, 1370 * 150000 / GAP, places=4)

    def test_nothing_without_a_line_a_gap_or_a_known_first(self):
        self.assertEqual(
            heloc_in_mortgage_total(901153, 700584, 4470, None, None), (0.0, 0.0)
        )
        self.assertEqual(
            heloc_in_mortgage_total(705000, 700584, 4470, None, 215000), (0.0, 0.0)
        )
        self.assertEqual(
            heloc_in_mortgage_total(901153, None, 4470, None, 215000), (0.0, 0.0)
        )


class TheGapCap(SimpleTestCase):
    """A gap over twice the line holds another loan too: nothing is split."""

    FIRST, LINE = 655805, 156135  # shaped on the backtest's false positive

    def split(self, gap):
        return heloc_in_mortgage_total(
            self.FIRST + gap, self.FIRST, None, None, self.LINE
        )[0]

    def test_a_gap_three_times_the_line_is_not_split(self):
        self.assertEqual(self.split(477299), 0.0)

    def test_up_to_twice_the_line_the_line_moves(self):
        self.assertEqual(self.split(2 * self.LINE), float(self.LINE))

    def test_just_past_twice_the_line_nothing_moves(self):
        self.assertEqual(self.split(2 * self.LINE + 1), 0.0)

    def test_a_line_drawn_past_its_recorded_amount_still_moves(self):
        # 79,731 on a 50,000 line (1.6x): a real line in the backtest.
        self.assertEqual(
            heloc_in_mortgage_total(353373, 273642, None, None, 50000)[0], 50000.0
        )


class Precedence(TestCase):
    databases = ["default", "for_auth"]

    def resolve(self, **kw):
        return resolve_heloc_totals_with_source({}, 930011, **kw)

    def test_used_when_nothing_better_is_on_file(self):
        self.assertEqual(
            self.resolve(title_heloc_mortgage=(GAP, 1765.0))[2:],
            ("derived", "title_mortgage"),
        )

    def test_a_line_found_in_revolving_and_a_rep_figure_both_win(self):
        self.assertEqual(
            self.resolve(title_heloc=50000, title_heloc_mortgage=(GAP, 1765.0))[3],
            "title",
        )
        self.assertEqual(
            self.resolve(
                heloc_balance_column=Decimal("55000"),
                title_heloc_mortgage=(GAP, 1765.0),
            )[3],
            "rep",
        )


SOETEN = dict(
    BASE,
    home_market_value=Decimal("1650000"),
    mortgage_overall_balance=Decimal("901153"),
    mortgage_highest_balance=Decimal("700584"),
    mortgage_monthly_payment=Decimal("4470"),
    mortgage_highest_payment=None,
    mortgage_current_rate=Decimal("2.50"),
    resolving_debt=Decimal("4765"),
    resolving_debt_monthly_payment=Decimal("78"),
    # mortgage + revolving exactly: no bureau home equity to recover.
    all_balances=Decimal("905918"),
    current_balances=Decimal("905918"),
    monthly_payment=Decimal("4548"),
)


class NoDoubleCount(TestCase):
    databases = ["default", "for_auth"]

    def test_a_heloc_already_outside_the_mortgage_total_stays_and_nothing_moves(self):
        # nmh 60,000 over revolving 4,765: a 55,235 HELOC outside the total.
        fd = {
            "revolvingDebt": 4765,
            "monthlyPayment": 5000,
            "mortgageMonthlyPayment": 4470,
        }
        balance, _, _, source = resolve_heloc_totals_with_source(
            fd,
            930013,
            non_mortgage_heloc_balances_raw=60000,
            title_heloc_mortgage=(GAP, 1765.0),
        )
        self.assertEqual((balance, source), (55235.0, "nmh"))

    def test_a_zero_residual_does_not_block_it(self):
        fd = {"revolvingDebt": 4765}
        self.assertEqual(
            resolve_heloc_totals_with_source(
                fd,
                930013,
                non_mortgage_heloc_balances_raw=4765,
                title_heloc_mortgage=(GAP, 1765.0),
            )[3],
            "title_mortgage",
        )


class ClientWithALineInTheMortgageTotal(TestCase):
    databases = ["default", "for_auth"]
    USER_ID = 930012

    def setUp(self):
        Users.objects.create(
            user_id=self.USER_ID,
            first_name="TEST",
            last_name="FOLDED",
            address="9 FOLDED WAY",
            city="CARLSBAD",
            state="CA",
            zip_code="92010",
            fico=760,
        )
        post_save.disconnect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )
        try:
            self.fs = FinancialStatus.objects.create(user_id=self.USER_ID, **SOETEN)
        finally:
            post_save.connect(
                financial_status_refresh_cached_savings, sender=FinancialStatus
            )
        PropertyRecord.objects.create(
            user_id=self.USER_ID,
            address_used="9 FOLDED WAY, CARLSBAD CA 92010",
            outcome=PropertyRecord.Outcome.HIT,
            payload=title(FIRST_LIEN, line()),
            name_confirmed=True,
            fetched_at=timezone.now(),
            heloc_amount=Decimal("215000"),
            heloc_lender_name="Financial Partners Cu",
        )

    def retitle(self, *entries):
        PropertyRecord.objects.filter(user_id=self.USER_ID).update(
            payload=title(*entries)
        )

    def calc(self):
        return views.get_user_financial_data(self.USER_ID)["calculated_data"]

    def test_the_line_leaves_the_first_mortgage_and_fills_the_heloc_row(self):
        fd = self.calc()["financialData"]
        self.assertEqual(fd["helocSource"], "title_mortgage")
        self.assertAlmostEqual(float(fd["mortgageOverallBalance"]), 700584, places=2)
        self.assertAlmostEqual(fd["helocBalance"], GAP, places=2)
        self.assertAlmostEqual(fd["helocMonthlyPayment"], 0.0088 * GAP, places=2)
        self.assertAlmostEqual(
            float(fd["mortgageMonthlyPayment"]), 4470 - 0.0088 * GAP, places=2
        )
        self.assertAlmostEqual(float(fd["revolvingDebt"]), 4765, places=2)

    def test_total_debt_is_unchanged_and_the_blended_rate_prices_the_heloc(self):
        on = self.calc()["calculatedData"]
        with override_settings(HELOC_SPLIT_FROM_TITLE=False):
            off = self.calc()["calculatedData"]
        self.assertAlmostEqual(
            on["totalCurrentBalance"], off["totalCurrentBalance"], places=2
        )
        self.assertGreater(on["currentBlendedRate"], off["currentBlendedRate"])

    def test_a_soft_pull_heloc_row_wins(self):
        SoftPullEntry.objects.create(
            user_id=self.USER_ID,
            category=SoftPullEntry.Category.HELOC,
            balance_amount=Decimal("200569"),
            payment_amount=Decimal("1500"),
            flag_for_including=True,
        )
        self.assertEqual(self.calc()["financialData"]["helocSource"], "soft_pull")

    def test_skipped_when_a_second_mortgage_is_on_file(self):
        FinancialStatus.objects.filter(user_id=self.USER_ID).update(
            second_mortgage_balance=Decimal("200000")
        )
        self.assertNotEqual(
            self.calc()["financialData"]["helocSource"], "title_mortgage"
        )

    def test_skipped_for_dscr_whose_total_is_a_portfolio(self):
        FinancialStatus.objects.filter(user_id=self.USER_ID).update(level=5)
        self.assertNotEqual(
            self.calc()["financialData"]["helocSource"], "title_mortgage"
        )

    def test_an_open_end_line_counts_as_the_title_second_lien(self):
        self.retitle(FIRST_LIEN, line("W"))
        self.assertEqual(self.calc()["financialData"]["helocSource"], "title_mortgage")

    def test_a_closed_end_second_moves_once_and_is_not_also_priced_from_the_deed(self):
        self.retitle(FIRST_LIEN, line("SAS", 215000, "Second"))
        calc = self.calc()
        self.assertEqual(calc["financialData"]["helocSource"], "title_mortgage")
        self.assertNotEqual(calc["financialData"]["secondMortgageSource"], "title")
        self.assertAlmostEqual(
            calc["calculatedData"]["totalCurrentBalance"], 901153 + 4765, places=0
        )

    def test_a_second_lien_recorded_after_the_credit_file_is_not_used(self):
        self.retitle(
            FIRST_LIEN, line(signed="2026-02-01")
        )  # the file is dated 2026-01-20
        self.assertNotEqual(
            self.calc()["financialData"]["helocSource"], "title_mortgage"
        )

    def test_without_a_second_lien_on_the_title_the_gap_stays_in_the_first(self):
        self.retitle(FIRST_LIEN)
        fd = self.calc()["financialData"]
        self.assertNotEqual(fd["helocSource"], "title_mortgage")
        self.assertAlmostEqual(float(fd["mortgageOverallBalance"]), 901153, places=2)


class TitleJuniorLine(SimpleTestCase):
    def test_every_junior_loan_type_counts_and_they_add(self):
        t = title(
            FIRST_LIEN,
            line("LOC", 50000),
            line("W", 20000),
            line("SAS", 40000, "Third"),
        )
        self.assertEqual(title_junior_line(t), 110000.0)

    def test_type_decides_not_the_vendors_position(self):
        # A VA refinance listed "Second" is not a second lien; a line listed "First" is.
        t = title(line("LOC", 156135, "First"), line("VA", 677150, "Second"))
        self.assertEqual(title_junior_line(t), 156135.0)

    def test_liens_signed_after_the_credit_file_do_not_count(self):
        t = title(FIRST_LIEN, line(signed="2026-02-01"))
        self.assertIsNone(title_junior_line(t, datetime.date(2026, 1, 20)))
        self.assertEqual(title_junior_line(t, "2026-03-01"), 215000.0)
