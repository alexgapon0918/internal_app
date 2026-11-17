"""Captured prospects must be readable, not just writable.

The capture view wrote ElementixProspect rows that nothing in the portal could
then display -- no list, no admin, no link. A rep could capture an investor and
have no way to confirm it landed or to find it again, which makes the capture
button feel broken even when it works.

Login setup mirrors test_elementix_views.py: the access-log signal binds DEBUG
at import time and the 2FA middleware redirects any user without a confirmed
device, so both have to be handled for an authenticated HTTP test.
"""

from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import ElementixProspect


# settings.py sets SECURE_SSL_REDIRECT unconditionally, so SecurityMiddleware
# 301s every test-client request before the view runs.
@override_settings(SECURE_SSL_REDIRECT=False)
class ProspectListTests(TestCase):
    databases = ["default", "for_auth"]

    def setUp(self):
        self.debug_patch = mock.patch("auth_app.signals.DEBUG", True)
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
        self.client.force_login(self.staff)
        self.otp_device = TOTPDevice.objects.create(
            user=self.staff, name="default", confirmed=True
        )
        self.otp_patch = mock.patch(
            "sales_app.middleware.devices_for_user", return_value=[self.otp_device]
        )
        self.otp_patch.start()
        self.addCleanup(self.otp_patch.stop)

        self.george = ElementixProspect.objects.create(
            elementix_person_id="elx-1",
            name="GEORGE KARTOZIA",
            state="FL",
            current_exposure=Decimal("1250000.00"),
            mortgage_count=16,
            ownership_count=13,
            created_by="rep",
        )
        self.maria = ElementixProspect.objects.create(
            elementix_person_id="elx-2",
            name="MARIA DELGADO",
            state="TX",
            created_by="rep",
        )

    def test_the_list_shows_captured_prospects(self):
        response = self.client.get(reverse("elementix_prospects"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "GEORGE KARTOZIA")
        self.assertContains(response, "MARIA DELGADO")

    def test_newest_capture_comes_first(self):
        body = self.client.get(reverse("elementix_prospects")).content.decode()
        self.assertLess(body.index("MARIA DELGADO"), body.index("GEORGE KARTOZIA"))

    def test_an_empty_list_says_so_rather_than_rendering_nothing(self):
        ElementixProspect.objects.all().delete()
        response = self.client.get(reverse("elementix_prospects"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No investors captured yet")

    def test_the_list_requires_a_login(self):
        self.client.logout()
        response = self.client.get(reverse("elementix_prospects"))
        self.assertEqual(response.status_code, 302)
