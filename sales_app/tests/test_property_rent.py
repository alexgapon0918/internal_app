"""EXSTNGIMPL-313: rent capture on the soft-pull page.

No vendor supplies rent. The book's own disclosure #4 promises rents are
"verified by lease or Form 1007 rent schedule, and the lower of actual and
market rent may be used" -- so it is rep-entered, and stays NULL until it is.

Filling rent from a listing feed would manufacture a confident DSCR that is
wrong in the borrower's favour, on the number the loan approval turns on.
These tests pin that it stays absent rather than guessed.

docs/superpowers/specs/2026-09-01-dscr-property-entry-design.md
"""

import json
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import PropertyEntry, Users

User = get_user_model()


@override_settings(SECURE_SSL_REDIRECT=False)
class RentEndpointBase(TestCase):
    def setUp(self):
        # Same test-client artifacts the Pre-Fi endpoint tests document: the
        # login signal writes a NOT-NULL ip_address, and Enforce2FAMiddleware
        # redirects any authenticated user with no confirmed OTP device.
        self.debug_patch = patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        self.staff = User.objects.create_user(
            username="rentrep", password="TestPass123!@#", email="rep@example.com"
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
            email="marcus@example.com",
            phone_number="1234567890",
            address="88 Lakeview Dr, Columbus, OH 43221",
        )
        self.prop = PropertyEntry.objects.create(
            user_id=self.lead.user_id,
            address="1428 Maple Ave\nColumbus, OH 43205",
            address_normalized="1428 MAPLE AVE COLUMBUS OH 43205",
            estimated_value=Decimal("410000"),
            owner_names="Bennett Property Group LLC",
        )
        self.url = reverse("save_property_rent", args=[self.lead.user_id])

    def _post(self, payload):
        return self.client.post(
            self.url, data=json.dumps(payload), content_type="application/json"
        )


class TestSaveRent(RentEndpointBase):
    def test_a_rep_can_record_rent_from_the_lease(self):
        resp = self._post(
            {
                "property_id": self.prop.id,
                "monthly_rent": "2850",
                "rent_source": "lease",
            }
        )
        self.assertEqual(resp.status_code, 200)

        self.prop.refresh_from_db()
        self.assertEqual(self.prop.monthly_rent, Decimal("2850"))
        self.assertEqual(self.prop.rent_source, "lease")
        self.assertIsNotNone(self.prop.rent_captured_at)

    def test_blank_rent_clears_it_rather_than_storing_zero(self):
        """Clearing a mistaken figure must restore 'unknown', not assert $0/mo.

        A property renting for nothing and a property whose rent nobody has
        entered are different facts, and a zero would flow into a DSCR as if
        it were measured.
        """
        self.prop.monthly_rent = Decimal("2850")
        self.prop.rent_source = "lease"
        self.prop.save()

        resp = self._post(
            {"property_id": self.prop.id, "monthly_rent": "", "rent_source": ""}
        )
        self.assertEqual(resp.status_code, 200)

        self.prop.refresh_from_db()
        self.assertIsNone(self.prop.monthly_rent)
        self.assertEqual(self.prop.rent_source, "")
        self.assertIsNone(self.prop.rent_captured_at)

    def test_rent_source_is_restricted_to_the_documented_vocabulary(self):
        resp = self._post(
            {
                "property_id": self.prop.id,
                "monthly_rent": "2850",
                "rent_source": "zillow",
            }
        )
        self.assertEqual(resp.status_code, 400)
        self.prop.refresh_from_db()
        self.assertIsNone(self.prop.monthly_rent)

    def test_a_non_numeric_rent_is_rejected(self):
        resp = self._post(
            {
                "property_id": self.prop.id,
                "monthly_rent": "about two thousand",
                "rent_source": "lease",
            }
        )
        self.assertEqual(resp.status_code, 400)
        self.prop.refresh_from_db()
        self.assertIsNone(self.prop.monthly_rent)

    def test_a_negative_rent_is_rejected(self):
        resp = self._post(
            {
                "property_id": self.prop.id,
                "monthly_rent": "-100",
                "rent_source": "lease",
            }
        )
        self.assertEqual(resp.status_code, 400)
        self.prop.refresh_from_db()
        self.assertIsNone(self.prop.monthly_rent)

    def test_rent_requires_a_source(self):
        """An unsourced figure cannot be labelled for provenance, and the whole
        point of capturing rent by hand is knowing where it came from."""
        resp = self._post(
            {"property_id": self.prop.id, "monthly_rent": "2850", "rent_source": ""}
        )
        self.assertEqual(resp.status_code, 400)
        self.prop.refresh_from_db()
        self.assertIsNone(self.prop.monthly_rent)


class TestRentEndpointAuthorisation(RentEndpointBase):
    def test_another_clients_property_cannot_be_written_through_this_url(self):
        """The URL carries a user_id and the body carries a property id.

        Nothing stops those disagreeing unless the view checks, and a rep who
        can view one client could otherwise edit any client's portfolio.
        """
        other = Users.objects.create(
            first_name="Other", last_name="Client", email="other@example.com"
        )
        other_prop = PropertyEntry.objects.create(
            user_id=other.user_id,
            address="99 Nowhere Rd, Austin, TX 78757",
            address_normalized="99 NOWHERE RD AUSTIN TX 78757",
        )

        resp = self._post(
            {
                "property_id": other_prop.id,
                "monthly_rent": "9999",
                "rent_source": "lease",
            }
        )

        self.assertEqual(resp.status_code, 404)
        other_prop.refresh_from_db()
        self.assertIsNone(other_prop.monthly_rent)

    def test_an_unknown_property_is_a_404_not_a_500(self):
        resp = self._post(
            {"property_id": 99999999, "monthly_rent": "1", "rent_source": "lease"}
        )
        self.assertEqual(resp.status_code, 404)

    def test_login_is_required(self):
        self.client.logout()
        resp = self._post(
            {
                "property_id": self.prop.id,
                "monthly_rent": "2850",
                "rent_source": "lease",
            }
        )
        self.assertIn(resp.status_code, (302, 403))


class TestSoftPullPageShowsThePortfolio(RentEndpointBase):
    def test_the_page_context_carries_the_properties(self):
        resp = self.client.get(reverse("soft_pull_view", args=[self.lead.user_id]))
        self.assertEqual(resp.status_code, 200)
        addresses = [p.address for p in resp.context["property_entries"]]
        self.assertIn("1428 Maple Ave\nColumbus, OH 43205", addresses)

    def test_the_primary_residence_sorts_first(self):
        """A rep reads their own home first; the rentals are the portfolio."""
        PropertyEntry.objects.create(
            user_id=self.lead.user_id,
            address="88 Lakeview Dr, Columbus, OH 43221",
            address_normalized="88 LAKEVIEW DR COLUMBUS OH 43221",
            is_primary=True,
        )
        resp = self.client.get(reverse("soft_pull_view", args=[self.lead.user_id]))
        self.assertTrue(resp.context["property_entries"][0].is_primary)

    def test_a_client_with_no_properties_gets_an_empty_list_not_an_error(self):
        PropertyEntry.objects.filter(user_id=self.lead.user_id).delete()
        resp = self.client.get(reverse("soft_pull_view", args=[self.lead.user_id]))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(list(resp.context["property_entries"]), [])


@override_settings(SECURE_SSL_REDIRECT=False)
class TestPortfolioPanelRenders(RentEndpointBase):
    """Context alone proves nothing -- the panel has to reach the page."""

    def test_the_panel_renders_the_property(self):
        resp = self.client.get(reverse("soft_pull_view", args=[self.lead.user_id]))
        self.assertContains(resp, "1428 Maple Ave")
        self.assertContains(resp, "Bennett Property Group LLC")
        self.assertContains(resp, "property-rent-input")

    def test_the_panel_is_absent_for_a_client_with_no_properties(self):
        """Most clients own one property or none. An empty panel on every soft
        pull is noise on a page that is already dense."""
        PropertyEntry.objects.filter(user_id=self.lead.user_id).delete()
        resp = self.client.get(reverse("soft_pull_view", args=[self.lead.user_id]))
        self.assertNotContains(resp, "propertyPortfolioTable")

    def test_a_recorded_rent_is_shown_back_to_the_rep(self):
        self.prop.monthly_rent = Decimal("2850")
        self.prop.rent_source = "lease"
        self.prop.save()
        resp = self.client.get(reverse("soft_pull_view", args=[self.lead.user_id]))
        self.assertContains(resp, "2850")

    def test_no_template_comment_leaks_to_the_page(self):
        """Django's {# #} is single-line only; a multi-line one renders.

        Caught in production markup once already this ticket
        (test_heloc_row_display.TestTemplateCommentsDoNotLeak).
        """
        from pathlib import Path

        from django.conf import settings

        source = (
            Path(settings.BASE_DIR)
            / "templates"
            / "partials"
            / "soft_pull_properties.html"
        ).read_text(encoding="utf-8")
        for number, line in enumerate(source.splitlines(), 1):
            if "{#" in line:
                self.assertIn("#}", line[line.index("{#") :], f"line {number}")
