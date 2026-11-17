"""Logging out twice must not 500.

Found in production 2026-09-29: an anonymous GET of /logout/ returns 500.

Django fires `user_logged_out` even when nobody was logged in -- hitting
/logout/ twice, following a stale bookmark, or logging out on an expired
session -- and in that case it passes `user=None`. `log_user_logout` wrote a
UserAccessLog row regardless, but `UserAccessLog.user` is a non-nullable
ForeignKey, so the insert raised IntegrityError and the request 500'd.

This lives in sales_app/tests/ rather than auth_app/tests.py because CI only
runs `sales_app.tests.*`; a guard nothing executes is not a guard.

The handler is a no-op while DEBUG is True, which it is in development, so
every test here patches DEBUG False to exercise the code path production
actually takes.
"""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from auth_app.models import UserAccessLog


@override_settings(SECURE_SSL_REDIRECT=False)
class TestLoggingOutWhenNobodyIsLoggedIn(TestCase):
    databases = ["default", "for_auth"]

    # An IP the handler can store. force_login builds a request with no
    # REMOTE_ADDR and ip_address is NOT NULL too, so logging in under the
    # production path would fail on a second, unrelated constraint -- which is
    # why sign-in happens with DEBUG True (handler off) and only the logout
    # under test runs with DEBUG False.
    IP = "198.51.100.7"

    def logging_on(self):
        """The production path: the handler actually writes."""
        return patch("auth_app.signals.DEBUG", False)

    def sign_in(self, username):
        user = get_user_model().objects.create_user(
            username=username, password="pw12345!"
        )
        # Enforce2FAMiddleware redirects an authenticated user with no
        # confirmed device to the setup page -- which 302s BEFORE logout_view
        # runs, so without this the logout never happens and the test passes
        # for the wrong reason.
        device = TOTPDevice.objects.create(
            user=user, name="default", confirmed=True
        )
        otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        otp_patch.start()
        self.addCleanup(otp_patch.stop)
        with patch("auth_app.signals.DEBUG", True):
            self.client.force_login(user)
        return user

    def logout(self):
        return self.client.get(reverse("logout"), REMOTE_ADDR=self.IP)

    def test_an_anonymous_logout_does_not_error(self):
        with self.logging_on():
            response = self.logout()
        self.assertEqual(response.status_code, 302)

    def test_an_anonymous_logout_records_nothing(self):
        # Nobody logged out, so there is no logout to record. A row with no
        # user would be noise in what is a security audit log.
        before = UserAccessLog.objects.count()
        with self.logging_on():
            self.logout()
        self.assertEqual(UserAccessLog.objects.count(), before)

    def test_logging_out_twice_does_not_error_on_the_second(self):
        # The reported shape: the second press of a Logout link.
        self.sign_in("doublelogout")
        with self.logging_on():
            first = self.logout()
            second = self.logout()
        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)

    def test_a_real_logout_is_still_recorded(self):
        # The guard must not buy its fix by silencing the audit trail.
        user = self.sign_in("reallogout")
        before = UserAccessLog.objects.filter(event="LOGOUT").count()
        with self.logging_on():
            self.logout()
        self.assertEqual(
            UserAccessLog.objects.filter(event="LOGOUT").count(), before + 1
        )
        row = UserAccessLog.objects.filter(event="LOGOUT").latest("timestamp")
        self.assertEqual(row.user_id, user.id)
        self.assertEqual(row.ip_address, self.IP)
