"""An Edit change to revolving, installment or auto reaches the total debt.

services.total_non_mortgage takes min(non-mortgage total, revolving +
installment + auto). The Edit form re-posts the stored non-mortgage total
("Total Non-Mortgage Balances") untouched, so a rep's raise to any part was
capped by it and changed nothing. The save now moves the total by what its
parts moved, unless the rep set the total too.
"""

from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db.models.signals import post_save
from django.test import SimpleTestCase, TestCase, override_settings
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import FinancialStatus, Users
from sales_app.signals import financial_status_refresh_cached_savings
from sales_app.views import get_user_financial_data, moved_non_mortgage_total


class TheRule(SimpleTestCase):
    def test_the_total_moves_with_its_parts(self):
        self.assertEqual(
            moved_non_mortgage_total(
                Decimal("45000"), Decimal("45000"), 45000.0, 55000.0
            ),
            Decimal("55000"),
        )
        self.assertEqual(
            moved_non_mortgage_total(
                Decimal("45000"), Decimal("45000"), 45000.0, 40000.0
            ),
            Decimal("40000"),
        )

    def test_a_total_the_rep_typed_is_kept(self):
        self.assertEqual(
            moved_non_mortgage_total(
                Decimal("45000"), Decimal("60000"), 45000.0, 55000.0
            ),
            Decimal("60000"),
        )

    def test_no_total_on_file_stays_none(self):
        self.assertIsNone(moved_non_mortgage_total(None, None, 45000.0, 55000.0))

    def test_never_below_zero(self):
        self.assertEqual(
            moved_non_mortgage_total(Decimal("5000"), Decimal("5000"), 45000.0, 0.0),
            Decimal("0"),
        )


@override_settings(SECURE_SSL_REDIRECT=False)
class EditReachesTheTotal(TestCase):
    databases = ["default", "for_auth"]
    USER_ID = 932001

    def setUp(self):
        Users.objects.create(
            user_id=self.USER_ID,
            first_name="TEST",
            last_name="CAP",
            address="1 CAP RD",
            city="DAYTON",
            state="OH",
            zip_code="45177",
            fico=700,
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
                home_market_value=Decimal("600000"),
                mortgage_overall_balance=Decimal("300000"),
                mortgage_highest_balance=Decimal("300000"),
                mortgage_monthly_payment=Decimal("2000"),
                mortgage_current_rate=Decimal("3.00"),
                mortgage_term_length=360,
                resolving_debt=Decimal("10000"),
                resolving_debt_monthly_payment=Decimal("300"),
                installment_debt=Decimal("20000"),
                installment_debt_wo_student_loan=Decimal("20000"),
                installment_total_monthly_payment=Decimal("400"),
                auto_loan_total_balance=Decimal("15000"),
                auto_loan_max_payment=Decimal("350"),
                all_balances=Decimal("345000"),
                current_balances=Decimal("45000"),
                non_mortgage_heloc_balances=Decimal("45000"),
                monthly_payment=Decimal("3050"),
            )
        finally:
            post_save.connect(
                financial_status_refresh_cached_savings, sender=FinancialStatus
            )
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)
        rep = get_user_model().objects.create_user(username="rep", password="pw12345!")
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        otp_patch.start()
        self.addCleanup(otp_patch.stop)

    def total_debt(self):
        calc = get_user_financial_data(self.USER_ID)["calculated_data"][
            "calculatedData"
        ]
        return calc["totalCurrentBalance"]

    def save(self, **fields):
        body = {
            "first_name": "TEST",
            "last_name": "CAP",
            "address": "1 CAP RD",
            "city": "DAYTON",
            "state": "OH",
            "zip": "45177",
            # The form re-posts the stored total as it was.
            "total_non_mortgage_balances": "45000",
        }
        body.update(fields)
        response = self.client.post(f"/user/{self.USER_ID}/edit/save/", body)
        self.assertTrue(response.json()["success"], response.json())

    def test_raising_revolving_raises_the_total_debt(self):
        before = self.total_debt()
        self.save(total_revolving_debt="20000")
        self.assertEqual(
            FinancialStatus.objects.get(
                user_id=self.USER_ID
            ).non_mortgage_heloc_balances,
            Decimal("55000"),
        )
        self.assertAlmostEqual(self.total_debt() - before, 10000, places=2)

    def test_raising_auto_raises_the_total_debt(self):
        before = self.total_debt()
        self.save(total_auto_loan_debt="25000")
        self.assertAlmostEqual(self.total_debt() - before, 10000, places=2)

    def test_a_total_typed_with_the_change_is_the_rep_s(self):
        self.save(total_revolving_debt="20000", total_non_mortgage_balances="50000")
        self.assertEqual(
            FinancialStatus.objects.get(
                user_id=self.USER_ID
            ).non_mortgage_heloc_balances,
            Decimal("50000"),
        )
