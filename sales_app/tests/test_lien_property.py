"""Other-property mortgages are not paid off (Salvador, 2026-10-26).

lien_property.place() puts each mortgage-type trade on the subject home or on
another property, on positive evidence only; the engine leaves the
other-property ones out of the plan (payoff, new loan, CLTV) and keeps them as
leftover debt in the DTI. On DSCR the mirror: the home's liens stay, the other
property's are paid off. A rep can pay one off anyway ("Pay off this one too").

Fixture, one VA cash-out client:

    home     WELLS FARGO   250,000   payment 1,800   (on the title)
    rental   ROCKET        150,000   payment 1,100   (a Pre-Fi rental's loan;
                                                      mapping.py files it as
                                                      a second mortgage)
    cards                   20,000   payment   600
"""

import datetime
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db.models.signals import post_save
from django.test import SimpleTestCase, TestCase, override_settings
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app import lien_property as LP
from sales_app.client_types import LEVEL_VA_CASHOUT
from sales_app.models import (
    ClientFieldEdit,
    FinancialStatus,
    PropertyEntry,
    PropertyLien,
    PropertyRecord,
    SoftPullEntry,
    Users,
)
from sales_app.signals import financial_status_refresh_cached_savings
from sales_app.utils.prefi.mapping import tradelines_to_rows
from sales_app.views import (
    _apply_soft_pull_row,
    _clean_opened_year,
    annotate_lien_rows,
    get_user_financial_data,
    update_financial_status_from_soft_pull,
)

FILE_DATE = datetime.date(2026, 9, 1)
HOME_LIEN = {
    "lender_name": "Wells Fargo Bank NA",
    "recording_date": datetime.date(2019, 5, 1),
}
RENTAL = ("12 RENTAL RD", [{"lender": "Rocket Mortgage LLC", "balance": 148000}])


def _place(lender, balance, **kw):
    kw.setdefault("title_liens", [HOME_LIEN])
    kw.setdefault("title_balance", 255000)
    kw.setdefault("credit_date", FILE_DATE)
    kw.setdefault("other_properties", [RENTAL])
    return LP.place(lender, balance, **kw)


class PlaceTests(SimpleTestCase):
    def test_branch_1_title_lien_by_lender(self):
        p = _place("WELLS FARGO HM MORTGAG", 90000)
        self.assertEqual((p.on, p.branch), (LP.SUBJECT, LP.BRANCH_TITLE))

    def test_branch_1_title_lien_by_balance(self):
        p = _place("NEWREZ", 240000)  # 6% from the title's estimate
        self.assertEqual((p.on, p.branch), (LP.SUBJECT, LP.BRANCH_TITLE))

    def test_branch_1_ignores_a_lien_recorded_after_the_file(self):
        later = dict(HOME_LIEN, recording_date=datetime.date(2026, 10, 1))
        p = _place("WELLS FARGO", 250000, title_liens=[later], other_properties=[])
        self.assertEqual((p.on, p.branch), (LP.SUBJECT, LP.BRANCH_UNVERIFIED))

    def test_branch_2_prefi_rental_by_lender_and_balance(self):
        p = _place("ROCKET MORTGAGE", 150000)
        self.assertEqual(
            (p.on, p.branch, p.property_key),
            (LP.OTHER, LP.BRANCH_OTHER_PROPERTY, "12 RENTAL RD"),
        )

    def test_branch_2_needs_the_balance_too(self):
        p = _place("ROCKET MORTGAGE", 100000)  # 32% off the rental's loan
        self.assertEqual(p.branch, LP.BRANCH_UNVERIFIED)

    def test_branch_3_free_and_clear_title_keeps_it_on_the_home(self):
        # Positive evidence only: a free-and-clear title is not evidence the
        # loan is elsewhere (27 of 27 such trades were the home's own).
        p = _place("ROCKET MORTGAGE", 100000, title_liens=[])
        self.assertEqual((p.on, p.branch), (LP.SUBJECT, LP.BRANCH_TITLE_MAY_BE_STALE))
        self.assertTrue(p.title_may_be_stale)

    def test_branch_3_no_title_keeps_it_on_the_home(self):
        p = _place("ROCKET MORTGAGE", 100000, title_liens=None, other_properties=[])
        self.assertEqual((p.on, p.branch), (LP.SUBJECT, LP.BRANCH_TITLE_MAY_BE_STALE))

    def test_other_property_evidence_still_wins_without_a_title(self):
        p = _place("ROCKET MORTGAGE", 150000, title_liens=[])
        self.assertEqual((p.on, p.branch), (LP.OTHER, LP.BRANCH_OTHER_PROPERTY))

    def test_branch_4_unverified_stays_on_the_subject(self):
        p = _place("ROCKET MORTGAGE", 100000, other_properties=[])
        self.assertEqual((p.on, p.branch), (LP.SUBJECT, LP.BRANCH_UNVERIFIED))
        self.assertTrue(p.unverified_property)
        self.assertFalse(p.title_may_be_stale)

    def test_title_wins_over_prefi(self):
        p = _place(
            "WELLS FARGO",
            148000,
            other_properties=[("X", [{"lender": "WELLS FARGO", "balance": 148000}])],
        )
        self.assertEqual(p.branch, LP.BRANCH_TITLE)

    def test_lender_key(self):
        self.assertEqual(LP.lender_key("Wells Fargo Bank, N.A."), "WELLS")
        self.assertEqual(LP.lender_key("NAVY FCU"), "NAVY")
        self.assertIsNone(LP.lender_key("Mortgage Bank"))


@override_settings(SECURE_SSL_REDIRECT=False)
class EngineTests(TestCase):
    databases = ("default", "for_auth")
    UID = 930701

    def setUp(self):
        Users.objects.create(
            user_id=self.UID,
            first_name="TEST",
            last_name="LIENS",
            address="1 MAIN ST",
            city="NEWARK",
            state="NJ",
            zip_code="07001",
            fico=720,
        )
        post_save.disconnect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )
        try:
            self.fs = FinancialStatus.objects.create(
                user_id=self.UID,
                created_at="2026-09-01",
                level=LEVEL_VA_CASHOUT,
                new_term_with_goodloan=360,
                home_market_value=Decimal(700000),
                home_market_value_source="manual",
                mortgage_current_rate=Decimal("4.00"),
                mortgage_term_length=360,
                bankcard_balance=Decimal(20000),
            )
        finally:
            post_save.connect(
                financial_status_refresh_cached_savings, sender=FinancialStatus
            )
        self.rental = self._row("second_mortgage", "ROCKET MORTGAGE", 150000, 1100)
        self._row("mortgage", "WELLS FARGO HM MORTGAG", 250000, 1800)
        self._row("revolving", "CHASE", 20000, 600)
        record = PropertyRecord.objects.create(
            user_id=self.UID,
            address_used="1 MAIN ST",
            outcome=PropertyRecord.Outcome.HIT,
            name_confirmed=True,
            payload={"data": {"estimatedMortgageBalance": 255000}},
        )
        PropertyLien.objects.create(
            user_id=self.UID, record=record, is_open=True, **HOME_LIEN
        )
        PropertyEntry.objects.create(
            user_id=self.UID,
            address="12 Rental Rd",
            address_normalized="12 RENTAL RD",
            is_primary=False,
            raw_payload={
                "OpenLoans": [
                    {"LenderName": "Rocket Mortgage LLC", "EstimatedBalance": 148000}
                ]
            },
        )
        self._save()

    def _row(self, category, lender, balance, payment, source="prefi"):
        return SoftPullEntry.objects.create(
            user_id=self.UID,
            user_fin_id=self.fs.financial_status_id,
            category=category,
            lender=lender,
            balance_amount=Decimal(balance),
            payment_amount=Decimal(payment),
            source=source,
            flag_for_including=True,
        )

    def _save(self):
        post_save.disconnect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )
        try:
            update_financial_status_from_soft_pull(
                self.UID, self.fs.financial_status_id
            )
        finally:
            post_save.connect(
                financial_status_refresh_cached_savings, sender=FinancialStatus
            )

    def _calc(self):
        return get_user_financial_data(self.UID)["calculated_data"]["calculatedData"]

    def _login(self):
        """A logged-in rep past the OTP gate (test_heloc_double_count's way)."""
        for target in ("auth_app.signals.DEBUG",):
            p = patch(target, True)
            p.start()
            self.addCleanup(p.stop)
        rep = get_user_model().objects.create_user(username="rep", password="pw12345!")
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        p = patch("sales_app.middleware.devices_for_user", return_value=[device])
        p.start()
        self.addCleanup(p.stop)

    def test_rental_mortgage_is_leftover_debt_not_payoff(self):
        calc = self._calc()
        self.assertEqual(calc["otherPropertyLienBalance"], 150000)
        self.assertEqual(calc["otherPropertyLienPayment"], 1100)
        self.assertEqual(calc["unverifiedPropertyLiens"], 0)
        self.assertEqual(calc["totalMortgageBalance"], 250000)  # the plan's
        self.assertEqual(calc["untickedDebtBalance"], 150000)
        self.assertEqual(calc["untickedDebtPayment"], 1100)
        self.assertEqual(calc["totalCurrentBalance"], 420000)  # still owed today
        self.assertAlmostEqual(
            calc["newTotalMonthlyPayment"],
            calc["newTotalPaymentGoodLoan"] + 1100,
            places=2,
        )

    def test_switch_off_pays_it_off_as_before(self):
        with override_settings(OTHER_PROPERTY_LIEN_RULE=False):
            calc = self._calc()
        self.assertNotIn("otherPropertyLienBalance", calc)
        self.assertEqual(calc["totalMortgageBalance"], 400000)

    def test_a_rental_row_the_rep_typed_is_paid_off(self):
        self.rental.source = "manual"
        self.rental.save()
        calc = self._calc()
        self.assertEqual(calc["otherPropertyLienBalance"], 0)
        self.assertEqual(calc["totalMortgageBalance"], 400000)

    def test_an_authorized_user_trade_is_left_as_it_is(self):
        self.rental.account_responsibility = "A"
        self.rental.save()
        calc = self._calc()
        self.assertEqual(calc["otherPropertyLienBalance"], 0)
        self.assertEqual(calc["totalMortgageBalance"], 400000)

    def test_dscr_pays_off_the_rental_and_keeps_the_home(self):
        FinancialStatus.objects.filter(pk=self.fs.pk).update(level=5)
        calc = self._calc()
        self.assertEqual(calc["otherPropertyLienBalance"], 250000)
        self.assertEqual(calc["totalMortgageBalance"], 150000)

    def test_bureau_mortgage_on_a_free_and_clear_home_stays_on_it(self):
        SoftPullEntry.objects.filter(user_id=self.UID).delete()
        PropertyLien.objects.filter(user_id=self.UID).delete()
        PropertyRecord.objects.filter(user_id=self.UID).update(
            outcome=PropertyRecord.Outcome.NO_MORTGAGE
        )
        FinancialStatus.objects.filter(pk=self.fs.pk).update(
            mortgage_overall_balance=Decimal(200000),
            mortgage_highest_balance=Decimal(200000),
            mortgage_monthly_payment=Decimal(1500),
            second_mortgage_balance=0,
            second_mortgage_monthly_payment=0,
            resolving_debt=Decimal(20000),
            resolving_debt_monthly_payment=Decimal(600),
            all_balances=Decimal(220000),
            monthly_payment=Decimal(2100),
        )
        calc = self._calc()
        self.assertEqual(calc["otherPropertyLienBalance"], 0)
        self.assertEqual(calc["titleMayBeStaleLiens"], 1)
        self.assertEqual(calc["totalMortgageBalance"], 200000)

    def test_a_forced_row_is_paid_off(self):
        self.rental.force_payoff = True
        self.rental.save()
        calc = self._calc()
        self.assertEqual(calc["otherPropertyLienBalance"], 0)
        self.assertEqual(calc["totalMortgageBalance"], 400000)

    def test_the_page_shows_the_left_out_row_unticked_with_the_button(self):
        entries = list(SoftPullEntry.objects.filter(user_id=self.UID))
        annotate_lien_rows(entries, self.fs)
        left_out = [e.lender for e in entries if e.left_out_other_property]
        self.assertEqual(left_out, ["ROCKET MORTGAGE"])
        self._login()
        with patch("sales_app.views._pull_title_record"):  # no vendor call
            response = self.client.get(f"/user/{self.UID}/soft_pull/")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn("Other property: not paid off", html)
        self.assertIn("Pay off this one too", html)
        self.assertEqual(html.count('data-left-out="1"'), 1)  # saved as ticked

    def test_pay_off_this_one_too(self):
        self._login()
        url = f"/user/{self.UID}/soft_pull/force_payoff/"
        response = self.client.post(
            url,
            {"entry_id": self.rental.id, "force": True},
            content_type="application/json",
        )
        self.assertEqual(response.json(), {"success": True, "force_payoff": True})
        self.rental.refresh_from_db()
        self.assertTrue(self.rental.force_payoff)
        self.assertEqual(self.rental.force_payoff_by, "rep")
        self.assertIsNotNone(self.rental.force_payoff_at)
        edit = ClientFieldEdit.objects.get(user_id=self.UID, field_key="force_payoff")
        self.assertEqual(
            (edit.old_value, edit.new_value, edit.edited_by), ("False", "True", "rep")
        )
        self.assertEqual(self._calc()["totalMortgageBalance"], 400000)
        # Another client's row cannot be reached through this client's URL.
        other = SoftPullEntry.objects.create(user_id=self.UID + 1, category="mortgage")
        response = self.client.post(
            url, {"entry_id": other.id, "force": True}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 404)


class OpenedYearTests(SimpleTestCase):
    def test_the_report_parser_s_year_reaches_the_row(self):
        rows = tradelines_to_rows(
            [
                {
                    "section": "real_estate",
                    "lender": "X",
                    "subtype": "Conventional",
                    "balance": 1000,
                    "opened_year": 2014,
                }
            ],
            1,
        )
        self.assertEqual(rows[0]["opened_year"], 2014)

    def test_a_save_keeps_it_unless_the_payload_says(self):
        entry = SoftPullEntry(pk=5, opened_year=2014)
        _apply_soft_pull_row(entry, {"category": "mortgage"}, user_id=1, user_fin_id=1)
        self.assertEqual(entry.opened_year, 2014)
        _apply_soft_pull_row(
            entry,
            {"category": "mortgage", "opened_year": "2019"},
            user_id=1,
            user_fin_id=1,
        )
        self.assertEqual(entry.opened_year, 2019)

    def test_only_a_plausible_year(self):
        self.assertIsNone(_clean_opened_year("19"))
        self.assertIsNone(_clean_opened_year("abc"))
        self.assertIsNone(_clean_opened_year(3000))
        self.assertEqual(_clean_opened_year(1998), 1998)
