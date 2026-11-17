"""The review queue: who is stuck, and why (EXSTNGIMPL-47).

27,760 of 225,462 clients are refused by the customer dashboard. The Lambda
tells them "our team has been notified" and writes a log line -- no team is
notified and no queue exists, so nobody can act on it. The calculations pipeline
now records a reason on the row; this is the page that reads it.

TestCase (not SimpleTestCase) -- these need the database. Run this module by
name; never run the full suite, which hangs in test_database.
"""

from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import FinancialStatus, Users


def _client(user_id, first, last, **status):
    Users.objects.create(
        user_id=user_id, first_name=first, last_name=last,
        address=f"{user_id} Main St", city="Hartford", state="CT",
        zip_code="06101",
    )
    # new_term_with_goodloan is NOT NULL in the pipeline-owned table.
    status.setdefault("new_term_with_goodloan", 360)
    FinancialStatus.objects.create(
        user_id=user_id, created_at=date(2026, 1, 1), **status
    )


class TestReviewFields(TestCase):
    """The four columns the pipeline writes."""

    databases = ["default", "for_auth"]

    def test_the_flag_is_three_way(self):
        _client(1, "Ann", "Green", needs_review=True, review_reasons="missing_purchase_date")
        _client(2, "Bob", "Blue", needs_review=False)
        _client(3, "Cid", "Grey")  # never evaluated

        self.assertTrue(FinancialStatus.objects.get(user_id=1).needs_review)
        self.assertFalse(FinancialStatus.objects.get(user_id=2).needs_review)
        self.assertIsNone(FinancialStatus.objects.get(user_id=3).needs_review)

    def test_imputation_flags_are_three_way_too(self):
        _client(1, "Ann", "Green", original_loan_date_imputed=True)
        row = FinancialStatus.objects.get(user_id=1)
        self.assertTrue(row.original_loan_date_imputed)
        self.assertIsNone(row.mortgage_current_rate_imputed)

    def test_the_new_fields_stay_last_in_the_model(self):
        # views.py builds the positional data[] list from __dict__, which
        # follows declaration order. A field inserted above shifts every index
        # services.py reads. See test_positional_contract.
        #
        # APPENDING is the sanctioned move, so this list grows at the end when a
        # column is legitimately added -- requested_cash_out did exactly that.
        # What must never change is the ORDER of the ones already here: that is
        # the failure this guard exists to catch.
        names = [f.name for f in FinancialStatus._meta.fields]
        self.assertEqual(
            names[-11:],
            [
                "original_loan_date_imputed",
                "mortgage_current_rate_imputed",
                "needs_review",
                "review_reasons",
                "requested_cash_out",
                "home_market_value_source",
                # EXSTNGIMPL-384 appended these two, which is the sanctioned
                # move -- the order above is unchanged, which is what this
                # guard exists to catch.
                "va_benefit_used_before",
                "va_funding_fee_exempt",
                # #485 appended heloc_payment, same sanctioned move.
                "heloc_payment",
                # The escrow check's two rep answers (0056), same move.
                "property_tax_exempt",
                "insurance_escrowed",
            ],
        )


# SECURE_SSL_REDIRECT is True in settings.py, so SecurityMiddleware 301s every
# self.client.get() before the view runs; auth_app's logged-in signal writes an
# access-log row needing an ip_address force_login cannot supply; and
# Enforce2FAMiddleware redirects a user with no confirmed OTP device. Same three
# workarounds as test_cash_available / test_delete_client_cleanup.
@override_settings(SECURE_SSL_REDIRECT=False)
class TestReviewQueueView(TestCase):
    databases = ["default", "for_auth"]

    def setUp(self):
        self.debug_patch = patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        User = get_user_model()
        self.rep = User.objects.create_user(
            username="review-rep@example.com", password="test-pass-12345"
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

    def test_it_lists_only_flagged_clients(self):
        _client(1, "Ann", "Green", needs_review=True, review_reasons="missing_purchase_date")
        _client(2, "Bob", "Blue", needs_review=False)
        _client(3, "Cid", "Grey")

        response = self.client.get(reverse("review_queue"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ann")
        self.assertNotContains(response, "Bob")
        self.assertNotContains(response, "Cid")

    def test_it_shows_the_reasons(self):
        _client(1, "Ann", "Green", needs_review=True,
                review_reasons="missing_purchase_date,name_mismatch")

        response = self.client.get(reverse("review_queue"))

        self.assertContains(response, "missing purchase date")
        self.assertContains(response, "borrower is not on the deed")

    def test_it_can_be_filtered_to_one_reason(self):
        _client(1, "Ann", "Green", needs_review=True, review_reasons="missing_purchase_date")
        _client(2, "Bob", "Blue", needs_review=True, review_reasons="name_mismatch")

        response = self.client.get(reverse("review_queue"), {"reason": "name_mismatch"})

        self.assertContains(response, "Bob")
        self.assertNotContains(response, "Ann")

    def test_an_empty_queue_says_so_rather_than_showing_a_bare_table(self):
        response = self.client.get(reverse("review_queue"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Nothing to review")

    def test_it_reads_the_row_the_dashboard_serves(self):
        # The customer dashboard serves the LOWEST financial_status_id
        # (getgoodloanaiuser/index.py orders by fs.financial_status_id ASC), so
        # the queue has to judge that same row. Reading the newest instead
        # would clear a client off the list while they are still locked out.
        Users.objects.create(
            user_id=1, first_name="Ann", last_name="Green", address="1 Main St",
            city="Hartford", state="CT", zip_code="06101",
        )
        oldest = FinancialStatus.objects.create(
            user_id=1, created_at=date(2026, 1, 1), new_term_with_goodloan=360,
            needs_review=True, review_reasons="missing_purchase_date",
        )
        newer = FinancialStatus.objects.create(
            user_id=1, created_at=date(2026, 6, 1), new_term_with_goodloan=360,
            needs_review=False,
        )
        self.assertLess(oldest.financial_status_id, newer.financial_status_id)

        response = self.client.get(reverse("review_queue"))

        self.assertContains(response, "Ann")

    def test_each_client_appears_once(self):
        Users.objects.create(
            user_id=1, first_name="Ann", last_name="Green", address="1 Main St",
            city="Hartford", state="CT", zip_code="06101",
        )
        for _ in range(3):
            FinancialStatus.objects.create(
                user_id=1, created_at=date(2026, 1, 1),
                new_term_with_goodloan=360,
                needs_review=True, review_reasons="missing_purchase_date",
            )

        response = self.client.get(reverse("review_queue"))

        self.assertEqual(response.content.decode().count("Ann"), 1)

    def test_it_requires_a_login(self):
        self.client.logout()
        response = self.client.get(reverse("review_queue"))
        self.assertEqual(response.status_code, 302)
