"""EXSTNGIMPL-299: the DSCR dashboard page and its gate.

Zaur scoped this page on 2026-08-07: "internal portal page first,
internal_sales_app route user/<id>/dscr_dashboard/ next to soft_pull_view,
gated on is_dscr_level()". These tests pin the gate, the empty state, and the
rule that an absent figure is rendered as a sentence rather than as a number
nobody measured.
"""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import FinancialStatus, PropertyEntry, SoftPullEntry, Users

User = get_user_model()


@override_settings(SECURE_SSL_REDIRECT=False)
class DashboardBase(TestCase):
    LEVEL = 5

    def setUp(self):
        # Same test-client artifacts the rent-endpoint tests document: the
        # login signal writes a NOT-NULL ip_address, and Enforce2FAMiddleware
        # redirects any authenticated user with no confirmed OTP device.
        self.debug_patch = patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        self.staff = User.objects.create_user(
            username="dscrrep", password="TestPass123!@#", email="rep@example.com"
        )
        self.client.force_login(self.staff)
        self.otp_device = TOTPDevice.objects.create(
            user=self.staff, name="default", confirmed=True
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

        self.lead = Users.objects.create(
            first_name="Marcus",
            last_name="Bennett",
            email="marcus-dash@example.com",
            phone_number="1234567890",
            address="88 Lakeview Dr, Columbus, OH 43221",
        )
        self.uid = self.lead.user_id
        self.fs = FinancialStatus.objects.create(
            user=self.lead,
            created_at=date.today(),
            home_market_value=Decimal("465000.00"),
            mortgage_overall_balance=Decimal("291687.00"),
            mortgage_monthly_payment=Decimal("1499.00"),
            mortgage_current_rate=Decimal("2.75"),
            mortgage_term_length=360,
            new_term_with_goodloan=360,
            level=self.LEVEL,
        )
        self.url = reverse("dscr_dashboard_view", args=[self.uid])


class TestGate(DashboardBase):
    def test_a_dscr_client_gets_the_dashboard(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "dscr_dashboard.html")


class TestNonDscrIsRedirected(DashboardBase):
    LEVEL = 1

    def test_a_non_dscr_client_is_sent_to_their_soft_pull_page(self):
        """Redirected, not 404'd.

        A rep reaching this URL for a non-DSCR client has almost always
        followed a stale tab or a pasted link, and the soft-pull page is where
        the same debts live for every other product.
        """
        resp = self.client.get(self.url)
        self.assertRedirects(
            resp,
            reverse("soft_pull_view", args=[self.uid]),
            fetch_redirect_response=False,
        )

    def test_the_debt_endpoint_refuses_a_non_dscr_client(self):
        resp = self.client.post(
            reverse("save_dscr_debts", args=[self.uid]),
            data="{}",
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 403)


class TestEmptyState(DashboardBase):
    def test_a_client_with_no_properties_is_told_so_not_shown_zeros(self):
        """For a DSCR client this is a data gap worth naming.

        Rendering a row of zeros would assert the client owns nothing, which we
        have no basis for. Note dscr_email.py records that as of 2026-09-10 NO
        DSCR client in production had a single property_entries row, so this is
        the state every real client is in today.
        """
        resp = self.client.get(self.url)
        self.assertContains(resp, "No properties on file")

    def test_dscr_is_not_rendered_as_zero_when_there_are_no_doors(self):
        resp = self.client.get(self.url)
        body = resp.content.decode()
        self.assertIn("No investment properties on file.", body)
        self.assertNotIn("0.00x", body)


class TestRenderedPortfolio(DashboardBase):
    def setUp(self):
        super().setUp()
        PropertyEntry.objects.create(
            user_id=self.uid,
            address="1428 Maple Ave",
            address_normalized="1428 MAPLE AVE",
            estimated_value=Decimal("400000"),
            open_loan_balance=Decimal("200000"),
            open_loan_payment=Decimal("1500"),
            monthly_rent=Decimal("3000"),
            rent_source="lease",
        )

    def test_the_ratio_renders_with_its_basis_when_escrow_is_missing(self):
        """A P&I-only ratio is flattering and the page has to say so."""
        resp = self.client.get(self.url)
        self.assertContains(resp, "2.00x")
        self.assertContains(resp, "optimistic")

    def test_a_pi_only_pass_is_shown_as_provisional_not_as_qualifying(self):
        """2.00x on P&I clears jane's 1.0x, but escrow can only lower it.

        The page must not tell a rep the file qualifies outright on a
        denominator that is still missing taxes, insurance and dues.
        """
        body = self.client.get(self.url).content.decode()
        self.assertIn('data-verdict="provisional"', body)
        self.assertIn("Qualifies on P&amp;I only.", body)
        self.assertNotIn("Qualifies on coverage.", body)
        self.assertIn("not the new loan", body)

    def test_a_declined_file_shows_no_cash_figure(self):
        PropertyEntry.objects.filter(user_id=self.uid).update(
            monthly_rent=Decimal("1000"), open_loan_balance=Decimal("380000")
        )
        body = self.client.get(self.url).content.decode()
        self.assertIn('data-verdict="declined"', body)
        self.assertIn("Does not qualify.", body)
        self.assertNotIn("available from the doors", body)

    def test_available_equity_is_shown_at_the_80_percent_cap(self):
        # 400,000 * 0.8 - 200,000 = 120,000
        self.assertContains(self.client.get(self.url), "120,000")


class TestBusinessPanel(DashboardBase):
    def test_the_business_panel_invites_the_debt_we_cannot_pull(self):
        """The reason the ticket exists: business lines of credit, equipment
        loans and entity-held obligations do not appear on a consumer pull."""
        resp = self.client.get(self.url)
        self.assertContains(resp, "Business Debts")
        # Asserted on a single rendered line -- the sentence in the template
        # wraps, so the full phrase never appears contiguously in the HTML.
        self.assertContains(resp, "No business debt recorded.")
        self.assertContains(resp, "on a consumer credit pull")

    def test_a_business_row_renders_in_the_business_panel(self):
        SoftPullEntry.objects.create(
            user_id=self.uid,
            category="business_loc",
            balance_amount=Decimal("75000"),
            payment_amount=Decimal("1200"),
        )
        resp = self.client.get(self.url)
        self.assertContains(resp, "75000")
