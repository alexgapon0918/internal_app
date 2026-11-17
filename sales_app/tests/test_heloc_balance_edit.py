"""The edit page must be able to STATE a HELOC balance, not just shift the estimate.

Background (user 302614, EUNICE MCCARRICK, reported 2026-08-24). The portal has
never stored a HELOC balance for anyone: `financial_status.heloc_balance` exists
but is NULL on all 229,065 prod rows, so `resolve_heloc_totals` falls through to
a residual --

    heloc = max(0, non_mortgage_heloc_balances - revolving - installment - auto)

-- and `services.py` then renders the screen figure as `residual + second
mortgage balance`. A rep who typed the real HELOC balance into the only nearby
box ("Second Mortgage Balance") saw it ADDED to the residual rather than
replacing it: $53,006 became $106,012.

`resolve_heloc_totals` already PREFERS the heloc_balance column over the
residual and labels it "measured" -- there was simply no input wired to it.
These tests pin that wiring: an entered balance replaces the estimate, and
clearing the box brings the estimate back.
"""

from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import FinancialStatus, Users
from sales_app.views import extract_financial_status_data, get_user_financial_data


# 302614's real prod row, trimmed to the columns the HELOC residual reads.
# The residual it produces is 176,936 - 0 - 123,930 - 0 = 53,006.
DERIVED_ESTIMATE = 53006.0


class TestHelocBalanceExtractedFromThePost(SimpleTestCase):
    """extract_financial_status_data is the only path from the edit form to the column."""

    def test_posted_heloc_balance_maps_onto_the_column(self):
        result = extract_financial_status_data({"heloc_balance": "53006"})
        self.assertEqual(result["heloc_balance"], Decimal("53006"))

    def test_currency_formatting_is_stripped_like_every_other_money_field(self):
        result = extract_financial_status_data({"heloc_balance": "$53,006.00"})
        self.assertEqual(result["heloc_balance"], Decimal("53006.00"))

    def test_an_empty_box_clears_the_column(self):
        """Clearing must reach the DB as NULL, not be skipped.

        NULL is what makes `resolve_heloc_totals` fall back to the residual, so
        this is the only way a rep can undo a mistyped balance. Every other
        money field on this form treats empty as "leave alone"; heloc_balance
        joins homeowners_insurance_annual in the clearable set instead.
        """
        result = extract_financial_status_data({"heloc_balance": ""})
        self.assertIn("heloc_balance", result)
        self.assertIsNone(result["heloc_balance"])


@override_settings(SECURE_SSL_REDIRECT=False)
class TestHelocBalanceEditOverwritesTheEstimate(TestCase):
    """The reported bug, end to end through the real save endpoint.

    SECURE_SSL_REDIRECT is True in production settings, so SecurityMiddleware
    301s the test client before the view runs (see TestPrefiAutosave).
    """

    databases = ["default", "for_auth"]

    USER_ID = 302614

    def setUp(self):
        from django.db.models.signals import post_save
        from sales_app.signals import financial_status_refresh_cached_savings

        Users.objects.create(
            user_id=self.USER_ID, first_name="EUNICE", last_name="MCCARRICK",
            address="1 COPPER LOOP", city="NEWARK", state="NJ", zip_code="07001",
            fico=600,
        )

        # The cached-savings receiver aborts the transaction on a bare test DB.
        post_save.disconnect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )
        try:
            FinancialStatus.objects.create(
                user_id=self.USER_ID,
                created_at="2026-06-03",
                level=1,
                new_term_with_goodloan=360,
                home_market_value=Decimal("491304.00"),
                purchase_price=Decimal("309000.00"),
                mortgage_overall_balance=Decimal("291776.00"),
                mortgage_monthly_payment=Decimal("2331.00"),
                mortgage_current_rate=Decimal("3.00"),
                mortgage_term_length=360,
                monthly_payment=Decimal("3662.76"),
                all_balances=Decimal("415706.00"),
                current_balances=Decimal("415706.00"),
                non_mortgage_heloc_balances=Decimal("176936.00"),
                installment_debt=Decimal("123930.00"),
                installment_debt_wo_student_loan=Decimal("123930.00"),
                installment_estimated_monthly_payment=Decimal("1331.76"),
                resolving_debt=Decimal("0.00"),
                resolving_debt_monthly_payment=Decimal("0.00"),
                second_mortgage_balance=Decimal("0.00"),
                second_mortgage_monthly_payment=Decimal("1000.00"),
                student_loan_balance=Decimal("0.00"),
                student_loan_payment=Decimal("0.00"),
                heloc_balance=None,
            )
        finally:
            post_save.connect(
                financial_status_refresh_cached_savings, sender=FinancialStatus
            )

        # log_user_login writes a NOT-NULL ip_address on every user_logged_in and
        # force_login builds a request with no REMOTE_ADDR; the signal binds
        # DEBUG at import, so the constant is patched rather than the setting.
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)

        rep = get_user_model().objects.create_user(
            username="rep", password="pw12345!"
        )
        self.client.force_login(rep)

        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        otp_patch.start()
        self.addCleanup(otp_patch.stop)

    def _screen_figure(self):
        """What user_detail.html prints on the 'Total HELOC / Second Mortgage' row."""
        data = get_user_financial_data(self.USER_ID)["calculated_data"]["financialData"]
        return data["helocSecondMortgageBalance"], data["helocProvenance"]

    def _save(self, **extra):
        """POST the edit form. Absent money fields are left alone by the view."""
        body = {
            "first_name": "EUNICE",
            "last_name": "MCCARRICK",
            "address": "1 COPPER LOOP",
            "city": "NEWARK",
            "state": "NJ",
            "zip": "07001",
        }
        body.update(extra)
        return self.client.post(f"/user/{self.USER_ID}/edit/save/", body)

    def test_untouched_record_shows_the_residual_estimate(self):
        """Baseline: nothing stores this number, it is arithmetic on other columns."""
        figure, provenance = self._screen_figure()
        self.assertAlmostEqual(figure, DERIVED_ESTIMATE, places=2)
        self.assertEqual(provenance, "derived")

    def test_saving_a_heloc_balance_replaces_the_estimate_rather_than_adding_to_it(self):
        """The bug: 80,000 must read as 80,000, not as 80,000 + the 53,006 estimate."""
        response = self._save(heloc_balance="80000")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"], response.json())

        stored = FinancialStatus.objects.get(user_id=self.USER_ID).heloc_balance
        self.assertEqual(stored, Decimal("80000"))

        figure, provenance = self._screen_figure()
        self.assertAlmostEqual(figure, 80000.0, places=2)
        self.assertEqual(provenance, "measured")

    def test_an_entered_balance_and_a_real_second_mortgage_still_sum(self):
        """Two different debts SHOULD add. Only adding a guess to a fact was wrong."""
        self._save(heloc_balance="80000", second_mortgage_balance="25000")
        figure, provenance = self._screen_figure()
        self.assertAlmostEqual(figure, 105000.0, places=2)
        self.assertEqual(provenance, "measured")

    def test_clearing_the_box_brings_the_estimate_back(self):
        self._save(heloc_balance="80000")
        self._save(heloc_balance="")

        self.assertIsNone(FinancialStatus.objects.get(user_id=self.USER_ID).heloc_balance)
        figure, provenance = self._screen_figure()
        self.assertAlmostEqual(figure, DERIVED_ESTIMATE, places=2)
        self.assertEqual(provenance, "derived")

    def test_edit_page_offers_a_heloc_balance_box(self):
        """Wiring the view without the input would leave the column unreachable."""
        response = self.client.get(f"/user/{self.USER_ID}/edit/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="heloc_balance"')
