"""The prospect table is a CAPTURE record, not a client.

`users` and `financial_status` are managed=False -- they belong to the
calculations pipeline. Nothing in this feature writes to them, and the test
at the bottom of this module is what keeps that true.
"""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import IntegrityError
from django.test import TestCase

from sales_app.models import ElementixProspect


class ElementixProspectModelTests(TestCase):
    def setUp(self):
        self.staff = get_user_model().objects.create_user(
            username="rep", password="x" * 12
        )

    def test_a_prospect_can_be_captured(self):
        p = ElementixProspect.objects.create(
            elementix_person_id="288bc70d",
            name="GEORGE KARTOZIA",
            state="MD",
            current_exposure="2000125.00",
            mortgage_count=16,
            ownership_count=10,
            entity_names=["VICEROY CAPITAL PARTNERS INC", "BSI HOLDINGS LLC"],
            created_by="rep",
        )
        self.assertEqual(p.entity_names[0], "VICEROY CAPITAL PARTNERS INC")

    def test_the_elementix_id_is_unique(self):
        ElementixProspect.objects.create(
            elementix_person_id="288bc70d", name="A", created_by="rep"
        )
        with self.assertRaises(IntegrityError):
            ElementixProspect.objects.create(
                elementix_person_id="288bc70d", name="B", created_by="rep"
            )

    def test_contact_stays_locked_by_default(self):
        p = ElementixProspect.objects.create(
            elementix_person_id="x", name="A", created_by="rep"
        )
        self.assertFalse(p.contact_unlocked)

    def test_the_table_is_django_managed(self):
        """managed=False tables drift silently and cost five CI runs once."""
        self.assertTrue(ElementixProspect._meta.managed)
        self.assertEqual(ElementixProspect._meta.db_table, "elementix_prospects")


from unittest import mock
from unittest.mock import patch

from django.test import override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import Users


# settings.py sets SECURE_SSL_REDIRECT unconditionally, so without this every
# self.client.get() 301s before the view ever runs.
@override_settings(SECURE_SSL_REDIRECT=False)
class CaptureViewTests(TestCase):
    # Same auth/OTP boilerplate as the other logged-in view tests in this
    # app (see test_prefi_endpoint.py, test_household_adverse.py): the
    # AuthRouter only exists outside of TESTING, but the "for_auth" alias is
    # still listed defensively, matching the rest of the suite.
    databases = ["default", "for_auth"]

    DETAIL = {
        "person": {
            "id": "288bc70d",
            "name": "GEORGE KARTOZIA",
            "state": "MD",
            "current_exposure": 2000125,
            "mortgage_count": 16,
            "entity_names": ["VICEROY CAPITAL PARTNERS INC"],
        },
        "entities": [],
        "loans": [],
        "properties": [],
        "distress": [],
        "source": "live",
        "notice": None,
    }

    def setUp(self):
        # auth_app.signals.log_user_login writes a NOT-NULL ip_address on
        # every user_logged_in signal. It binds DEBUG at import time (`from
        # sales_app.settings import DEBUG`), so override_settings can't
        # reach it; the test client's force_login() builds a request with no
        # REMOTE_ADDR, so the insert fails. Patch the module constant to
        # True -- exactly the signal's own "don't log while
        # developing/testing" intent. Pure test-client artifact: in
        # production DEBUG is False and real requests always carry an IP.
        self.debug_patch = patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        self.staff = get_user_model().objects.create_user(
            username="rep", password="Str0ngPass!234"
        )
        # Investor Search is gated on can_access_investor_search
        # (EXSTNGIMPL-322 AC 1). Re-fetch after granting: permission lookups
        # are cached per user instance, so has_perm would otherwise keep
        # answering from the pre-grant cache.
        self.staff.user_permissions.add(
            Permission.objects.get(codename="can_access_investor_search")
        )
        self.staff = get_user_model().objects.get(pk=self.staff.pk)
        self.url = reverse("elementix_create_prospect", args=["288bc70d"])

        # Enforce2FAMiddleware redirects any authenticated user with no
        # confirmed OTP device to two_factor:setup, so every authenticated
        # HTTP test must attach a confirmed device and patch devices_for_user.
        self.client.force_login(self.staff)
        self.otp_device = TOTPDevice.objects.create(
            user=self.staff, name="default", confirmed=True
        )
        self.otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[self.otp_device]
        )
        self.otp_patch.start()
        self.addCleanup(self.otp_patch.stop)

    def test_login_is_required(self):
        self.client.logout()
        resp = self.client.post(self.url)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(ElementixProspect.objects.count(), 0)

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_capture_creates_one_row(self):
        with mock.patch(
            "sales_app.views.elementix_source.person_detail", return_value=self.DETAIL
        ):
            self.client.post(self.url)
        p = ElementixProspect.objects.get()
        self.assertEqual(p.name, "GEORGE KARTOZIA")
        self.assertEqual(p.state, "MD")
        self.assertEqual(p.created_by, self.staff.get_username())

    def test_capture_is_idempotent(self):
        with mock.patch(
            "sales_app.views.elementix_source.person_detail", return_value=self.DETAIL
        ):
            self.client.post(self.url)
            self.client.post(self.url)
        self.assertEqual(ElementixProspect.objects.count(), 1)

    def test_capture_writes_nothing_to_the_pipeline_owned_users_table(self):
        """The whole point of the separate table. If this ever fails, an
        investor has been injected into the calculations pipeline's data."""
        before = Users.objects.count()
        with mock.patch(
            "sales_app.views.elementix_source.person_detail", return_value=self.DETAIL
        ):
            self.client.post(self.url)
        self.assertEqual(Users.objects.count(), before)

    def test_an_unknown_person_is_not_captured(self):
        with mock.patch(
            "sales_app.views.elementix_source.person_detail", return_value=None
        ):
            resp = self.client.post(self.url)
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(ElementixProspect.objects.count(), 0)

    def test_capture_success_message_renders_on_the_redirected_page(self):
        """IMPORTANT: neither elementix template had a {% for message in
        messages %} block, so all three messages.* calls in this view --
        success, already-captured, and (now) the fixture refusal -- were
        swallowed. A rep clicking the button got a byte-identical reload
        with no sign a row was written."""
        with mock.patch(
            "sales_app.views.elementix_source.person_detail", return_value=self.DETAIL
        ):
            resp = self.client.post(self.url, follow=True)
        self.assertContains(resp, "captured as a prospect")

    def test_fixture_sourced_person_is_not_captured(self):
        """CRITICAL: an invented fixture person -- Marcus Delgado, $3.1M
        exposure -- must never become a real prospect row. The demo path is
        `auto` mode with no key configured, which shows the "Sample data...
        do not quote these numbers" banner directly above this same button,
        so refusing at the write is the only thing that makes that banner
        true. No schema change: refusing needs no provenance column, and
        migration 0023 is already committed and correctly numbered."""
        fixture_detail = dict(self.DETAIL, source="fixture", notice="no key configured")
        with mock.patch(
            "sales_app.views.elementix_source.person_detail",
            return_value=fixture_detail,
        ):
            resp = self.client.post(self.url, follow=True)
        self.assertEqual(ElementixProspect.objects.count(), 0)
        self.assertContains(resp, "cannot be captured")
