"""
Authentication tests for login/logout flows, role-based permissions, and 2FA.

Not run by CI until ISA-03, so they had drifted: every class now needs
AuthTestCase below for the two reasons it gives.
"""

from django.test import TestCase, Client, override_settings
from django.urls import reverse
from django.contrib.auth import get_user_model
from django_otp.plugins.otp_totp.models import TOTPDevice
from unittest.mock import patch

User = get_user_model()


@override_settings(SECURE_SSL_REDIRECT=False)
class AuthTestCase(TestCase):
    """Base for every class here.

    * SECURE_SSL_REDIRECT off: settings.py turns it on, and SecurityMiddleware
      answers a plain test-client request with a 301 to https before the view
      (or the login redirect) ever runs.
    * auth_app.signals.DEBUG patched to True: log_user_login writes a NOT-NULL
      ip_address on every login, and force_login builds a request with no
      REMOTE_ADDR. The signal binds DEBUG at import, so override_settings
      cannot reach it -- same workaround as PrefiEndpointBase in
      sales_app/tests/test_prefi_endpoint.py. In production every real request
      carries an IP.
    """

    databases = ["default", "for_auth"]

    def setUp(self):
        super().setUp()
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)


class LoginLogoutFlowTests(AuthTestCase):
    """Test login and logout user flows"""

    databases = ["default", "for_auth"]

    @classmethod
    def setUpTestData(cls):
        """Create test user once for all tests in this class"""
        cls.username = "testuser"
        cls.password = "TestPass123!@#"
        cls.user = User.objects.create_user(
            username=cls.username, password=cls.password, email="test@example.com"
        )

    def setUp(self):
        """Create a new client for each test"""
        super().setUp()
        self.client = Client()

    def test_unauthenticated_user_redirected_to_login(self):
        """Test that unauthenticated users are redirected to login page"""
        response = self.client.get(reverse("user_list"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/account/login", response.url)

    def test_user_can_login(self):
        """Test that a user can log in successfully"""
        self.client.force_login(self.user)
        # Not health_check: HealthCheckMiddleware answers /health/ before
        # AuthenticationMiddleware runs, so that request never has a user.
        # The 2FA setup page is reachable by a logged-in user with no device.
        response = self.client.get(reverse("two_factor:setup"))
        self.assertEqual(response.wsgi_request.user.username, self.username)
        self.assertTrue(response.wsgi_request.user.is_authenticated)

    def test_logout_redirects_appropriately(self):
        """Test that logout works and redirects"""
        self.client.force_login(self.user)
        response = self.client.get(reverse("logout"))

        self.assertEqual(response.status_code, 302)
        self.assertIn("/account/", response.url)

    def test_after_logout_cannot_access_protected_pages(self):
        """Test that after logout, user cannot access protected pages"""
        self.client.force_login(self.user)
        self.client.get(reverse("logout"))

        response = self.client.get(reverse("user_list"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/account/", response.url)


class TwoFactorAuthenticationTests(AuthTestCase):
    """Test 2FA enforcement and flows"""

    databases = ["default", "for_auth"]

    @classmethod
    def setUpTestData(cls):
        """Create test user once for all tests in this class"""
        cls.user = User.objects.create_user(
            username="2fauser", password="TestPass123!@#", email="2fa@example.com"
        )

    def setUp(self):
        """Create a new client for each test"""
        super().setUp()
        self.client = Client()

    def test_user_without_2fa_redirected_to_setup(self):
        """Test that users without 2FA are redirected to setup"""
        self.client.force_login(self.user)
        response = self.client.get(reverse("user_list"))

        self.assertEqual(response.status_code, 302)
        self.assertIn("setup", response.url)

    def test_user_with_2fa_can_access_protected_pages(self):
        """Test that users with 2FA can access protected pages"""
        device = TOTPDevice.objects.create(
            user=self.user, name="default", confirmed=True
        )

        self.client.force_login(self.user)

        with patch("sales_app.middleware.devices_for_user", return_value=[device]):
            response = self.client.get(reverse("health_check"))
            self.assertEqual(response.status_code, 200)

    def test_2fa_setup_accessible_without_device(self):
        """Test that 2FA setup page is accessible even without a device"""
        self.client.force_login(self.user)
        response = self.client.get(reverse("two_factor:setup"))
        self.assertEqual(response.status_code, 200)

    def test_user_can_have_multiple_2fa_devices(self):
        """Test that a user can have multiple 2FA devices"""
        TOTPDevice.objects.create(user=self.user, name="device1", confirmed=True)
        TOTPDevice.objects.create(user=self.user, name="device2", confirmed=True)

        devices = TOTPDevice.objects.filter(user=self.user, confirmed=True)
        self.assertEqual(devices.count(), 2)

    def test_unconfirmed_2fa_device_not_active(self):
        """Test that unconfirmed 2FA devices don't grant access"""
        TOTPDevice.objects.create(user=self.user, name="unconfirmed", confirmed=False)

        self.client.force_login(self.user)

        with patch("sales_app.middleware.devices_for_user", return_value=[]):
            response = self.client.get(reverse("user_list"))
            self.assertEqual(response.status_code, 302)
            self.assertIn("setup", response.url)


class RoleBasedPermissionsTests(AuthTestCase):
    """Test role-based permissions and access control"""

    databases = ["default", "for_auth"]

    @classmethod
    def setUpTestData(cls):
        """Create test users with different permissions once for all tests in this class"""
        from django.contrib.auth.models import Permission

        # Regular user with no special permissions
        cls.regular_user = User.objects.create_user(
            username="regularuser",
            password="TestPass123!@#",
            email="regular@example.com",
        )

        # User with bulk PDF generation permission
        cls.bulk_pdf_user = User.objects.create_user(
            username="bulkpdfuser",
            password="TestPass123!@#",
            email="bulkpdf@example.com",
        )
        bulk_pdf_perm = Permission.objects.get(
            codename="can_access_bulk_pdf_generation"
        )
        cls.bulk_pdf_user.user_permissions.add(bulk_pdf_perm)

        # User with delete client permission
        cls.delete_user = User.objects.create_user(
            username="deleteuser", password="TestPass123!@#", email="delete@example.com"
        )
        delete_perm = Permission.objects.get(codename="can_delete_client")
        cls.delete_user.user_permissions.add(delete_perm)

        # Superuser with all permissions
        cls.superuser = User.objects.create_superuser(
            username="superuser", password="TestPass123!@#", email="super@example.com"
        )

    def setUp(self):
        """Create a new client for each test"""
        super().setUp()
        self.client = Client()

    def test_regular_user_blocked_from_bulk_pdf_generation(self):
        """Test that regular users cannot access bulk PDF generation"""
        device = TOTPDevice.objects.create(
            user=self.regular_user, name="default", confirmed=True
        )

        self.client.force_login(self.regular_user)

        with patch("sales_app.middleware.devices_for_user", return_value=[device]):
            response = self.client.get(reverse("bulk_pdf_generation"))
            self.assertEqual(response.status_code, 403)

    def test_user_with_permission_can_access_bulk_pdf_generation(self):
        """Test that users with permission can access bulk PDF generation"""
        device = TOTPDevice.objects.create(
            user=self.bulk_pdf_user, name="default", confirmed=True
        )

        self.client.force_login(self.bulk_pdf_user)

        with patch("sales_app.middleware.devices_for_user", return_value=[device]):
            response = self.client.get(reverse("bulk_pdf_generation"))
            self.assertNotEqual(response.status_code, 403)

    def test_regular_user_blocked_from_delete_client(self):
        """Test that regular users cannot delete clients"""
        device = TOTPDevice.objects.create(
            user=self.regular_user, name="default", confirmed=True
        )

        self.client.force_login(self.regular_user)

        with patch("sales_app.middleware.devices_for_user", return_value=[device]):
            response = self.client.post(reverse("delete_client", args=[999999]))
            self.assertEqual(response.status_code, 403)

    def test_user_with_permission_can_access_delete_function(self):
        """Test that users with delete permission pass permission check"""
        device = TOTPDevice.objects.create(
            user=self.delete_user, name="default", confirmed=True
        )

        self.client.force_login(self.delete_user)

        with patch("sales_app.middleware.devices_for_user", return_value=[device]):
            response = self.client.post(reverse("delete_client", args=[999999]))
            self.assertNotEqual(response.status_code, 403)

    def test_superuser_has_all_permissions(self):
        """Test that superuser has all permissions"""
        self.assertTrue(self.superuser.is_superuser)
        self.assertTrue(
            self.superuser.has_perm("auth_app.can_access_bulk_pdf_generation")
        )
        self.assertTrue(self.superuser.has_perm("auth_app.can_delete_client"))

    def test_permissions_can_be_checked_programmatically(self):
        """Test that permissions can be checked programmatically"""
        self.assertTrue(
            self.bulk_pdf_user.has_perm("auth_app.can_access_bulk_pdf_generation")
        )
        self.assertFalse(self.bulk_pdf_user.has_perm("auth_app.can_delete_client"))

        # Delete user
        self.assertTrue(self.delete_user.has_perm("auth_app.can_delete_client"))
        self.assertFalse(
            self.delete_user.has_perm("auth_app.can_access_bulk_pdf_generation")
        )

        # Regular user
        self.assertFalse(
            self.regular_user.has_perm("auth_app.can_access_bulk_pdf_generation")
        )
        self.assertFalse(self.regular_user.has_perm("auth_app.can_delete_client"))


class TwoFactorLoginFlowTests(AuthTestCase):
    """The real 2FA sign-in, end to end: the password step, then a TOTP code
    computed from the device's own key -- no patching of devices_for_user.

    Added with ISA-18: the Django 5.2 / django-two-factor-auth 1.18 /
    django-otp 1.7 upgrade is exactly where this could break without any
    other test noticing.
    """

    PASSWORD = "TestPass123!@#"

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="otpflow", password=cls.PASSWORD, email="otpflow@example.com"
        )
        cls.device = TOTPDevice.objects.create(
            user=cls.user, name="default", confirmed=True
        )

    def _post(self, step, **fields):
        data = {"login_view-current_step": step}
        data.update({f"{step}-{k}": v for k, v in fields.items()})
        return self.client.post(reverse("two_factor:login"), data)

    def _current_token(self):
        from django_otp.oath import totp

        d = self.device
        code = totp(d.bin_key, step=d.step, t0=d.t0, digits=d.digits, drift=d.drift)
        return f"{code:0{d.digits}d}"

    def test_password_then_token_signs_in_and_opens_the_client_list(self):
        response = self._post("auth", username="otpflow", password=self.PASSWORD)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="token-otp_token"')
        self.assertNotIn("_auth_user_id", self.client.session)

        response = self._post("token", otp_token=self._current_token())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.user.pk)
        self.assertEqual(
            self.client.session.get("otp_device_id"), self.device.persistent_id
        )

        response = self.client.get(reverse("user_list"))
        self.assertEqual(response.status_code, 200)

    def test_a_wrong_token_does_not_sign_in(self):
        self._post("auth", username="otpflow", password=self.PASSWORD)
        good = self._current_token()
        bad = f"{(int(good) + 1) % 10**self.device.digits:0{self.device.digits}d}"
        response = self._post("token", otp_token=bad)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_a_wrong_password_never_reaches_the_token_step(self):
        response = self._post("auth", username="otpflow", password="wrong")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="token-otp_token"')
        self.assertNotIn("_auth_user_id", self.client.session)
