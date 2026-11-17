"""Cash available block on the Soft pull page (EXSTNGIMPL-334)."""

from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from unittest.mock import patch
from django_otp.plugins.otp_totp.models import TOTPDevice
from django.contrib.auth import get_user_model

from sales_app.services import (
    DEFAULT_LOAN_TERM,
    additional_monthly_payment_from_cash,
    build_cash_available_block,
    cash_supported_by_additional_payment,
    calculate_payment_without_escrow,
)
from sales_app.tests.test_household_linking import make_client


class TestCashAvailableMath(SimpleTestCase):
    def test_payment_matches_amortization_helper(self):
        cash = 50000.0
        rate = 0.075
        payment = additional_monthly_payment_from_cash(cash, rate, 360)
        expected = calculate_payment_without_escrow(
            annual_interest_rate=rate, loan_amount=cash, total_periods=360
        )
        self.assertAlmostEqual(payment, abs(expected), places=2)

    def test_cash_and_payment_round_trip(self):
        cash = 50000.0
        rate = 0.075
        payment = additional_monthly_payment_from_cash(cash, rate, 360)
        restored = cash_supported_by_additional_payment(payment, rate, 360)
        self.assertAlmostEqual(restored, cash, delta=1.0)

    def test_zero_cash_and_zero_payment(self):
        self.assertEqual(additional_monthly_payment_from_cash(0, 0.0675), 0.0)
        self.assertEqual(cash_supported_by_additional_payment(0, 0.0675), 0.0)

    def test_zero_rate_uses_simple_division(self):
        self.assertEqual(additional_monthly_payment_from_cash(36000, 0, 360), 100.0)
        self.assertEqual(cash_supported_by_additional_payment(100, 0, 360), 36000.0)


class TestBuildCashAvailableBlock(SimpleTestCase):
    def test_empty_payload_returns_zeros(self):
        block = build_cash_available_block(None)
        self.assertEqual(block["home_value"], 0.0)
        self.assertEqual(block["total"], 0.0)
        # No quote, no rate: nothing is invented (2026-10-19).
        self.assertIsNone(block["rate"])
        self.assertEqual(block["term"], DEFAULT_LOAN_TERM)

    def test_prefills_home_deferred_escrow_and_additional(self):
        calculated = {
            "financialData": {
                "homeMarketValue": 350000,
                "newTermWithGoodloan": 360,
            },
            "calculatedData": {
                "personalizedGoodloanRate": 0.075,
                "newLoanAmountGoodLoan": 300000,
                "twoDeferredPayments": 10000,
                "estimatedMonthlyEscrow": 1000,
                "cashBenefitDeferredPayment5Escrows": 15000,
                "extraCashWithScenario2": None,
            },
        }
        block = build_cash_available_block(calculated)
        self.assertEqual(block["home_value"], 350000.0)
        self.assertEqual(block["additional_cash"], 50000.0)
        self.assertEqual(block["deferred_payments"], 10000.0)
        # 4.5 months of taxes and insurance (Salvador, 2026-10-19, ISA-07;
        # EXSTNGIMPL-311 had four). cashBenefitDeferredPayment5Escrows above is
        # deliberately ignored here: preferring it once made the row show one
        # number of months while the total counted another, so the block did
        # not add up. The row is its own two halves.
        self.assertEqual(block["escrow_refund"], 4500.0)
        self.assertEqual(block["deferred_and_escrow"], 14500.0)
        # Cash rows only: 50,000 additional + 14,500 deferred/escrow. The
        # estimated home value used to be summed in as well, which made the
        # button read "Add $1,072,617 Cash" for client 356150 against an
        # $836,000 home. It is the basis the cash is measured against, not cash
        # the client receives, so it is shown but not totalled.
        self.assertEqual(block["total"], 64500.0)
        self.assertGreater(block["additional_payment"], 0)

    def test_scenario_two_cash_wins_over_remaining_equity(self):
        calculated = {
            "financialData": {"homeMarketValue": 350000, "newTermWithGoodloan": 360},
            "calculatedData": {
                "personalizedGoodloanRate": 0.075,
                "newLoanAmountGoodLoan": 200000,
                "extraCashWithScenario2": 50000,
                "twoDeferredPayments": 0,
                "estimatedMonthlyEscrow": 0,
                "cashBenefitDeferredPayment5Escrows": 0,
            },
        }
        block = build_cash_available_block(calculated)
        self.assertEqual(block["additional_cash"], 50000.0)


@override_settings(SECURE_SSL_REDIRECT=False)
class TestCashAvailableSoftPullPage(TestCase):
    databases = ["default", "for_auth"]

    def setUp(self):
        self.debug_patch = patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        User = get_user_model()
        self.rep = User.objects.create_user(
            username="cash-available-rep@example.com", password="test-pass-12345"
        )
        self.client.force_login(self.rep)
        self.otp_device = TOTPDevice.objects.create(
            user=self.rep, name="default", confirmed=True
        )
        self.otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[self.otp_device]
        )
        self.otp_patch.start()
        self.addCleanup(self.otp_patch.stop)

        # Opening the soft-pull page pulls the title record from the paid vendor.
        pull_patch = patch("sales_app.completeness.store.fetch_and_store")
        pull_patch.start()
        self.addCleanup(pull_patch.stop)

        self.user_id = 933400
        from sales_app.models import FinancialStatus, Users

        FinancialStatus.objects.filter(user_id=self.user_id).delete()
        Users.objects.filter(user_id=self.user_id).delete()
        make_client(self.user_id, "Cash", "Available", "1 Cash St", "92101", "")

    def test_block_renders_after_debt_totals(self):
        resp = self.client.get(reverse("soft_pull_view", args=[self.user_id]))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn('id="cashAvailableBlock"', html)
        self.assertIn("CASH AVAILABLE", html)
        self.assertIn("Estimated Home Value", html)
        self.assertIn("Additional", html)
        self.assertIn("Deferred Payments and Escrow", html)
        self.assertIn("Add", html)
        self.assertIn("300,000", html)
        self.assertLess(
            html.find("Total With Mortgage"),
            html.find('id="cashAvailableBlock"'),
        )
