"""A HELOC the title records but the bureau files as revolving, split back out.

A credit-union or bank line often reports to the bureau as revolving debt, not
home equity, so the file carries it as card debt at card interest and shows no
HELOC. The title records the line, and the revolving payment gives it away:
cards pay about 3% of balance a month, a HELOC line about 0.88%.

Fixture, shaped on a real file (VA cash-out, Orlando; title: a $243,000 credit
line recorded 05/27/2025 behind the 2021 VA first):

    revolving  156,640 / 2,176 a month   -> 1.39% of balance, too low for cards
    split:     cards 37,621 / 1,128.63   HELOC 119,018.87 / 1,047.37
               (119,018.87 = (3% x 156,640 - 2,176) / (3% - 0.88%))

Also the profile-open trigger around it: a stale title record is pulled again,
and Data Validation says why it can't run instead of vanishing.
"""

import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.db import DatabaseError
from django.db.models.signals import post_save
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from sales_app import title_check, views
from sales_app.models import FinancialStatus, PropertyRecord, SoftPullEntry, Users
from sales_app.services import (
    heloc_in_revolving_by_payment,
    resolve_heloc_totals_with_source,
)
from sales_app.signals import financial_status_refresh_cached_savings
from sales_app.tests.test_title_check import CLIENT, NOW, _data, _file, _loan, _record

HELOC = 119018.8679245283   # (0.03 x 156,640 - 2,176) / 0.0212
LINE = _loan(position="Second", loanType="Credit Line (Revolving) / Heloc", loanTypeCode="LOC",
             amount=243000, lenderName="Liberty Fcu", documentDate="2025-05-27T00:00:00.000Z")


class TheSplit(SimpleTestCase):
    def test_a_revolving_payment_too_low_for_cards_holds_a_heloc(self):
        self.assertAlmostEqual(heloc_in_revolving_by_payment(156640, 2176, 243000), HELOC, places=4)

    def test_revolving_paid_like_cards_holds_none(self):
        self.assertEqual(heloc_in_revolving_by_payment(156640, 0.03 * 156640, 243000), 0.0)
        self.assertEqual(heloc_in_revolving_by_payment(156640, 5000, 243000), 0.0)

    def test_the_draw_never_exceeds_the_recorded_line(self):
        self.assertEqual(heloc_in_revolving_by_payment(156640, 2176, 50000), 50000.0)

    def test_the_measured_card_balance_always_stays_in_revolving(self):
        # Cards of 60,000 on file leave at most 96,640 to be the HELOC.
        self.assertAlmostEqual(heloc_in_revolving_by_payment(156640, 2176, 243000, bankcard=60000), 96640.0, places=4)

    def test_nothing_without_a_line_or_with_small_balances(self):
        self.assertEqual(heloc_in_revolving_by_payment(156640, 2176, None), 0.0)
        self.assertEqual(heloc_in_revolving_by_payment(8000, 40, 243000), 0.0)


class Precedence(TestCase):
    databases = ["default", "for_auth"]

    def resolve(self, **kw):
        return resolve_heloc_totals_with_source({}, 930001, **kw)

    def test_the_title_heloc_is_used_when_nothing_better_is_on_file(self):
        balance, payment, provenance, source = self.resolve(title_heloc=HELOC)
        self.assertEqual((provenance, source), ("derived", "title"))
        self.assertAlmostEqual(payment, 0.0088 * HELOC, places=4)

    def test_the_bureaus_own_home_equity_and_a_rep_figure_both_win(self):
        self.assertEqual(self.resolve(title_heloc=HELOC, bureau_equity=60000)[3], "all_balances")
        self.assertEqual(self.resolve(title_heloc=HELOC, heloc_balance_column=Decimal("55000"))[3], "rep")


BASE = dict(
    created_at="2026-01-20", level=1, new_term_with_goodloan=360,
    home_market_value=Decimal("567061"), home_market_value_source="manual",
    purchase_price=Decimal("305000"), mortgage_overall_balance=Decimal("245337"),
    mortgage_highest_balance=Decimal("245337"), mortgage_monthly_payment=Decimal("1541"),
    mortgage_current_rate=Decimal("2.70"), mortgage_term_length=360,
    installment_debt=Decimal("0"), installment_debt_wo_student_loan=Decimal("0"),
    installment_estimated_monthly_payment=Decimal("0"),
    student_loan_balance=Decimal("0"), student_loan_payment=Decimal("0"),
    auto_loan_total_balance=Decimal("0"), non_mortgage_heloc_balances=None,
    bankcard_balance=None, heloc_balance=None,
    resolving_debt=Decimal("156640"), resolving_debt_monthly_payment=Decimal("2176"),
    # mortgage + revolving exactly: no bureau home equity to recover.
    all_balances=Decimal("401977"), current_balances=Decimal("401977"),
    monthly_payment=Decimal("3717"),
)


class ClientWithATitleLine(TestCase):
    databases = ["default", "for_auth"]
    USER_ID = 930002

    def setUp(self):
        Users.objects.create(
            user_id=self.USER_ID, first_name="TEST", last_name="LINE",
            address="5 HIDDEN WAY", city="ORLANDO", state="FL", zip_code="32819", fico=757,
        )
        post_save.disconnect(financial_status_refresh_cached_savings, sender=FinancialStatus)
        try:
            self.fs = FinancialStatus.objects.create(user_id=self.USER_ID, **BASE)
        finally:
            post_save.connect(financial_status_refresh_cached_savings, sender=FinancialStatus)
        self.record = PropertyRecord.objects.create(
            user_id=self.USER_ID, address_used="5 HIDDEN WAY, ORLANDO FL 32819",
            outcome=PropertyRecord.Outcome.HIT, payload={"data": {}}, name_confirmed=True,
            fetched_at=timezone.now(), heloc_amount=Decimal("243000"), heloc_lender_name="Liberty Fcu",
        )

    def calc(self):
        return views.get_user_financial_data(self.USER_ID)["calculated_data"]

    def test_the_line_leaves_revolving_and_counts_as_a_heloc(self):
        fd = self.calc()["financialData"]
        self.assertEqual(fd["helocSource"], "title")
        self.assertAlmostEqual(fd["helocBalance"], HELOC, places=2)
        self.assertAlmostEqual(float(fd["revolvingDebt"]), 156640 - HELOC, places=2)
        self.assertAlmostEqual(float(fd["revolvingDebtMonthlyPayment"]), 2176 - 0.0088 * HELOC, places=2)

    def test_total_debt_and_payment_are_unchanged_only_reclassified(self):
        with_split = self.calc()["calculatedData"]
        with override_settings(HELOC_SPLIT_FROM_TITLE=False):
            without = self.calc()["calculatedData"]
        self.assertAlmostEqual(with_split["totalCurrentBalance"], without["totalCurrentBalance"], places=2)
        self.assertAlmostEqual(with_split["nonMortgageBalance"], without["nonMortgageBalance"] - HELOC, places=2)

    def test_the_heloc_part_is_no_longer_priced_at_card_interest(self):
        with override_settings(HELOC_SPLIT_FROM_TITLE=False):
            fd_off = views.get_user_financial_data(self.USER_ID)
        fd_on = views.get_user_financial_data(self.USER_ID)
        key = "totalCreditCardInterestWithCurrentHabits"
        self.assertLess(fd_on["calculated_data"]["calculatedData"][key],
                        fd_off["calculated_data"]["calculatedData"][key])

    def test_a_record_for_another_address_is_not_used(self):
        Users.objects.filter(pk=self.USER_ID).update(address="99 OTHER RD")
        self.assertNotEqual(self.calc()["financialData"]["helocSource"], "title")

    def test_an_unconfirmed_record_is_not_used(self):
        PropertyRecord.objects.filter(user_id=self.USER_ID).update(name_confirmed=False)
        self.assertNotEqual(self.calc()["financialData"]["helocSource"], "title")

    def test_a_soft_pulled_client_is_left_alone(self):
        SoftPullEntry.objects.create(
            user_id=self.USER_ID, user_fin_id=self.fs.financial_status_id,
            category=SoftPullEntry.Category.REVOLVING, balance_amount=Decimal("30000"),
            payment_amount=Decimal("900"), flag_for_including=True,
        )
        self.assertNotEqual(self.calc()["financialData"]["helocSource"], "title")


class DataValidationRule(SimpleTestCase):
    def check(self, fs):
        record = _record(_data(loans=[_loan(), LINE]))
        return {f.key: f for f in title_check.run_checks(CLIENT, fs, record, now=NOW)}

    def test_a_line_revolving_pays_like_is_a_warning_with_the_split(self):
        fs = _file(resolving_debt=Decimal("156640"), resolving_debt_monthly_payment=Decimal("2176"), bankcard_balance=None)
        finding = self.check(fs)["heloc_in_revolving"]
        self.assertEqual(finding.severity, title_check.WARNING)
        self.assertIn("$243,000 credit line from Liberty Fcu, recorded 05/27/2025", finding.message)
        self.assertIn("1.39%", finding.message)
        self.assertIn("about $119,019 (76%)", finding.message)
        self.assertEqual(finding.title_display, "$243,000 line, about $119,019 drawn")

    def test_a_line_revolving_does_not_hide_stays_a_note(self):
        fs = _file(resolving_debt=Decimal("20000"), resolving_debt_monthly_payment=Decimal("600"))
        findings = self.check(fs)
        self.assertNotIn("heloc_in_revolving", findings)
        self.assertEqual(findings["heloc"].severity, title_check.INFO)


class OpenFileTrigger(SimpleTestCase):
    def test_a_record_past_the_cooldown_is_refreshed(self):
        now = timezone.now()
        fresh = SimpleNamespace(outcome=PropertyRecord.Outcome.HIT, fetched_at=now - datetime.timedelta(days=30))
        stale = SimpleNamespace(outcome=PropertyRecord.Outcome.HIT, fetched_at=now - datetime.timedelta(days=200))
        self.assertFalse(views._needs_refresh(fresh, now=now))
        self.assertTrue(views._needs_refresh(stale, now=now))
        self.assertTrue(views._needs_refresh(None, now=now))

    def test_no_record_says_why(self):
        user = SimpleNamespace(address="5 HIDDEN WAY")
        with patch.object(views, "config", return_value=""):
            self.assertIn("REAL_ESTATE_API_KEY is not set", views._no_title_record_reason(user))
        with patch.object(views, "config", return_value="key"), patch.object(views, "remaining_for_live", return_value=0):
            self.assertIn("budget is used up", views._no_title_record_reason(user))
        with patch.object(views, "config", return_value="key"):
            self.assertIn("no address", views._no_title_record_reason(SimpleNamespace(address="")))


class ValidationNeverVanishes(TestCase):
    databases = ["default", "for_auth"]
    USER_ID = 930003

    def setUp(self):
        self.user = Users.objects.create(
            user_id=self.USER_ID, first_name="CORTENIA", last_name="JUSTBOURGEOIS",
            address="9606 PORTAL CT", city="SUMMERVILLE", state="SC", zip_code="29485", fico=700,
        )
        PropertyRecord.objects.create(
            user_id=self.USER_ID, address_used="9606 PORTAL CT, SUMMERVILLE SC 29485",
            outcome=PropertyRecord.Outcome.HIT, payload={"data": _data(owners=("SMITH FAMILY TRUST",))},
            name_confirmed=True, fetched_at=timezone.now(),
        )

    def test_a_missing_resolutions_table_shows_the_findings_read_only(self):
        with patch.object(views.TitleCheckResolution.objects, "filter", side_effect=DatabaseError("no table")):
            check = views._title_check_safely(self.user, _file())
        self.assertEqual(check.status, "checked")
        self.assertIn("ownership", {f.key for f in check.open})
        self.assertFalse(check.can_resolve)
        self.assertFalse(check.blocking)          # a lock nobody can lift is worse than none
        self.assertIn("run migrate", check.notice)

    def test_any_other_failure_shows_a_chip_not_nothing(self):
        with patch.object(views.title_check, "run_checks", side_effect=ValueError("bad payload")):
            check = views._title_check_safely(self.user, _file())
        self.assertEqual(check.status, "unusable")
        self.assertIn("couldn't run", check.summary)


class StaleRecordIsPulledOnOpen(TestCase):
    databases = ["default", "for_auth"]
    USER_ID = 930004

    def setUp(self):
        self.user = Users.objects.create(
            user_id=self.USER_ID, first_name="TEST", last_name="STALE",
            address="1 MAIN ST", city="NEWARK", state="NJ", zip_code="07001", fico=700,
        )

    def store(self, days_old):
        PropertyRecord.objects.update_or_create(
            user_id=self.USER_ID,
            defaults=dict(address_used="1 MAIN ST, NEWARK NJ 07001", outcome=PropertyRecord.Outcome.HIT,
                          payload={"data": {}}, name_confirmed=True,
                          fetched_at=timezone.now() - datetime.timedelta(days=days_old)),
        )

    @patch("sales_app.completeness.store.fetch_and_store")
    def test_a_stale_record_is_pulled_again_and_a_fresh_one_is_not(self, fetch):
        self.store(days_old=30)
        views._pull_title_record(self.user)
        fetch.assert_not_called()
        self.store(days_old=200)
        views._pull_title_record(self.user)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(fetch.call_args.kwargs["caller"], "page_view")
