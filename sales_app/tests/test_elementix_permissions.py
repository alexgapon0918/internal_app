"""Investor Search is admin/manager only, enforced server-side.

The permission is declared on InternalUser (auth_app), NOT on a sales_app
model. Verified against prod 2026-09-25: auth_permission exists in the
`django-internal-users` database and does NOT exist in `goodloan`. sales_app
migrates against `default` (goodloan), so create_permissions would have
nowhere to write the row and the permission would never exist in production.

Under TESTING both aliases point at one database with routers disabled, so a
sales_app permission passes this entire suite and fails only in prod -- the
same shape as the cross-database ForeignKey in migration 0027. The app_label
is asserted precisely so that mistake cannot be reintroduced.
"""

from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice


class InvestorSearchPermissionTests(TestCase):
    databases = ["default", "for_auth"]

    def test_the_permission_exists(self):
        self.assertTrue(
            Permission.objects.filter(
                codename="can_access_investor_search"
            ).exists()
        )

    def test_it_is_declared_on_auth_app_not_sales_app(self):
        perm = Permission.objects.get(codename="can_access_investor_search")
        self.assertEqual(perm.content_type.app_label, "auth_app")


# settings.py sets SECURE_SSL_REDIRECT unconditionally, so SecurityMiddleware
# 301s every test-client request before the view runs.
@override_settings(SECURE_SSL_REDIRECT=False)
class InvestorSearchGateTests(TestCase):
    databases = ["default", "for_auth"]

    # AC 1 requires the check in the query/render, not just hidden nav. Each
    # URL is asserted directly, so hiding a link can never satisfy this.
    GATED_URLS = (
        ("elementix_search", ()),
        ("elementix_prospects", ()),
        ("elementix_person", ("f1a2b3c4-0000-4000-8000-000000000001",)),
    )

    def _login(self, username):
        user = get_user_model().objects.create_user(
            username=username, password="Str0ngPass!234"
        )
        self.client.force_login(user)
        device = TOTPDevice.objects.create(user=user, name="default", confirmed=True)
        patch = mock.patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        patch.start()
        self.addCleanup(patch.stop)
        return user

    def setUp(self):
        self.debug_patch = mock.patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

    def test_a_logged_in_rep_without_the_permission_is_refused(self):
        self._login("rep")
        for name, args in self.GATED_URLS:
            with self.subTest(url=name):
                response = self.client.get(reverse(name, args=args))
                self.assertEqual(response.status_code, 403)

    def test_a_manager_with_the_permission_is_let_through(self):
        manager = self._login("manager")
        manager.user_permissions.add(
            Permission.objects.get(codename="can_access_investor_search")
        )
        # Permission caching is per-instance; re-fetch so has_perm re-reads.
        self.client.force_login(get_user_model().objects.get(pk=manager.pk))

        # Asserts against the SEARCH page, not /elementix/captured/. Any gated
        # URL proves the permission grants access, and the captured list is
        # the one that queries elementix_prospects -- a table whose schema is
        # stale on the shared CI database, where migration 0027 is recorded as
        # applied but was later rewritten in place (created_by went from a
        # ForeignKey to a username string). CI runs keepdb=True against a
        # long-lived shared database, so that rewrite never re-runs there and
        # the column is missing. Three modules are already excluded from
        # ci-cd.yml for exactly this; using the search page keeps THIS module
        # running in CI instead of becoming a fourth.
        response = self.client.get(reverse("elementix_search"))
        self.assertEqual(response.status_code, 200)

    def test_the_capture_post_is_gated_too(self):
        self._login("rep")
        response = self.client.post(
            reverse(
                "elementix_create_prospect",
                args=("f1a2b3c4-0000-4000-8000-000000000001",),
            )
        )
        self.assertEqual(response.status_code, 403)
