"""EXSTNGIMPL-328: client email copy, greeting, and fixed officer NMLS."""

from datetime import datetime
from unittest.mock import MagicMock

from django.template.loader import render_to_string
from django.test import SimpleTestCase
from django.utils import timezone

from sales_app.figures import with_display
from sales_app.views import (
    LOAN_OFFICER_NMLS,
    NMLS_OFFICER_NAME,
    greeting_for_send_time,
    loan_officer_display_name,
    payoff_timeline_label,
)


class Blank(dict):
    def __missing__(self, key):
        if hasattr(dict, key):
            raise KeyError(key)
        return 0


def email_context(**overrides):
    base = {
        "user": Blank(user_id=1, first_name="Steven", last_name="Pyles"),
        "email_greeting": "Good Evening",
        "loan_officer_name": "Vanessa Cortes",
        "nmls_officer_name": NMLS_OFFICER_NAME,
        "loan_officer_nmls": LOAN_OFFICER_NMLS,
        "payoff_timeline": "1-5 Years",
        "has_cognito_account": True,
        "username_database": "steven.pyles",
        "password_database": "SecretPass1",
        "payment_date_options": [{"value": "2026-10-01", "display": "October 1st"}],
        "show_effective_rate_benefit": False,
        "calculated_data": with_display(
            {
                "calculatedData": Blank(
                    paymentReduction=1842,
                    totalAvailableCashOut=42000,
                    totalMonthlySavingsWithTaxes=2100,
                    potentialTaxBenefitsStartingFirstYear=3600,
                    nonMortgageBalance=28000,
                    totalMonthlyPayment=3100,
                    effectiveRateWithGoodLoan="3.10%",
                ),
                "financialData": Blank(mortgageMonthlyPayment=1900),
                "userData": Blank(),
            }
        ),
    }
    base.update(overrides)
    return base


class GreetingAndOfficerHelpersTests(SimpleTestCase):
    def test_greeting_follows_local_hour(self):
        tz = timezone.get_current_timezone()
        morning = timezone.make_aware(datetime(2026, 8, 24, 8, 0), tz)
        afternoon = timezone.make_aware(datetime(2026, 8, 24, 14, 0), tz)
        evening = timezone.make_aware(datetime(2026, 8, 24, 19, 0), tz)
        self.assertEqual(greeting_for_send_time(morning), "Good Morning")
        self.assertEqual(greeting_for_send_time(afternoon), "Good Afternoon")
        self.assertEqual(greeting_for_send_time(evening), "Good Evening")

    def test_officer_name_uses_full_name(self):
        user = MagicMock()
        user.get_full_name.return_value = "Vanessa Cortes"
        user.get_username.return_value = "vcortes"
        self.assertEqual(loan_officer_display_name(user), "Vanessa Cortes")

    def test_officer_name_falls_back_to_username(self):
        user = MagicMock()
        user.get_full_name.return_value = "  "
        user.get_username.return_value = "vcortes"
        self.assertEqual(loan_officer_display_name(user), "vcortes")

    def test_payoff_timeline_buckets_years(self):
        self.assertEqual(payoff_timeline_label(36), "1-5 Years")
        self.assertEqual(payoff_timeline_label(96), "5-10 Years")
        self.assertEqual(payoff_timeline_label(None), "—")


class ClientEmailTemplateTests(SimpleTestCase):
    def render(self, **overrides):
        return render_to_string("email_template.html", email_context(**overrides))

    def test_copy_and_mid_sentence_bold(self):
        html = self.render()
        self.assertIn("<strong>Good Evening Steven,</strong>", html)
        self.assertIn(
            '<strong>over <span data-figure="monthly_savings">$2,100</span> per month. It will also give you</strong> tax benefits',
            html,
        )
        self.assertIn("Cash Available", html)
        self.assertNotIn("Effective Rate", html)
        self.assertIn("Monthly Savings with Potential Tax Benefits", html)
        self.assertIn("$42,000", html)
        self.assertIn("1-5 Years", html)
        self.assertIn(
            "<u>If you have more debt or higher payments, you will likely save more.</u>",
            html,
        )
        self.assertIn("Your Personalized Dashboard", html)
        self.assertIn("<strong>steven.pyles</strong>", html)
        self.assertIn("George Kartozia's NMLS # is 1472265", html)
        self.assertIn("Best, Vanessa Cortes", html)
        self.assertIn("https://goodloan.ai/", html)
        self.assertIn("nmlsconsumeraccess.org", html)
        self.assertIn(
            "COMPANY/1972491", html
        )  # company license link stays company NMLS
        self.assertNotIn("Vanessa Cortes's NMLS", html)

    def test_effective_rate_rotates_in_when_book_logic_says_so(self):
        html = self.render(show_effective_rate_benefit=True)
        self.assertIn("Effective Rate", html)
        self.assertIn("3.10%", html)
        self.assertNotIn("Cash Available", html)
        self.assertNotIn("$42,000", html)

    def test_blank_credentials_are_not_emitted(self):
        html = self.render(
            has_cognito_account=False,
            username_database="",
            password_database="",
        )
        self.assertNotIn("Username <strong></strong>", html)
        self.assertIn("You can find us here:", html)
        self.assertNotIn("Your Personalized Dashboard", html)
