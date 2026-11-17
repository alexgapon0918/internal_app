"""A pull that never left this server must not appear as a vendor transaction.

EXSTNGIMPL-376 review. prefi_prequalifications is, by its own docstring, the
"FCRA consent + vendor transaction record" and "the audit record proving
permissible purpose", with rows append-only. prefi_prequalify files every
PreFiError into it as a "Failure".

This ticket added a check that refuses an impossible name BEFORE the request,
so no inquiry is billed. That is the point of it -- but it also meant a name
this server rejected was recorded identically to one the vendor rejected.
Production holds 24 genuine Failure rows today and the branch is unmerged, so
this is caught before any non-event reaches the table.

These count rows, because the claim is about what lands in the table.
"""

import os
from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import FinancialStatus, PreFiPrequalification, Users


# EXSTNGIMPL-376 pipeline fix. prequalify() builds its auth header BEFORE the
# stubbed transport is reached -- _headers() is evaluated as an argument to
# requests.post -- so config("PREFI_API_TOKEN") runs even though no request is
# made. CI has no such variable and decouple raises UndefinedValueError, which
# surfaced as five errors here and one 502 in test_prefi_audit_trail.
#
# It passed locally only because every run of these tests was given
# PREFI_API_TOKEN=dummy on the command line; the value is not in .env either.
# A unit test that stubs the vendor must not need a real credential, so one is
# supplied for the module's lifetime. The header is still built by the real
# _headers(), which keeps that path exercised.
_TOKEN_PATCH = patch.dict(os.environ, {"PREFI_API_TOKEN": "test-token-not-a-real-credential"})


def setUpModule():
    _TOKEN_PATCH.start()


def tearDownModule():
    _TOKEN_PATCH.stop()




@override_settings(SECURE_SSL_REDIRECT=False)
class TheAuditTableRecordsOnlyRealCallsTests(TestCase):
    databases = ["default", "for_auth"]
    UID = 9376

    def setUp(self):
        self.user = Users.objects.create(
            user_id=self.UID, first_name="Ann", last_name="Smith",
            address="1 Test St", zip_code="92101", city="San Diego", state="CA",
            email="ann@example.com", phone_number="5125550100",
        )
        FinancialStatus.objects.create(
            user=self.user, level=1, created_at=date.today(),
            new_term_with_goodloan=360,
        )
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)
        rep = get_user_model().objects.create_user(username="rep376", password="pw12345!")
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        otp = patch("sales_app.middleware.devices_for_user", return_value=[device])
        otp.start()
        self.addCleanup(otp.stop)

    def _pull(self):
        return self.client.post(
            f"/user/{self.UID}/soft_pull/prefi/",
            {"consent": True, "consent_ip": "203.0.113.4"},
            content_type="application/json",
        )

    def _rows(self):
        return PreFiPrequalification.objects.filter(user_id=self.UID)

    def test_a_name_this_server_refuses_writes_no_row(self):
        """Nothing was sent, so there is no transaction to prove."""
        self.user.first_name = "PORFIRIO/TUBENS"
        self.user.save(update_fields=["first_name"])

        with patch("sales_app.utils.prefi.client.requests.post") as posted:
            response = self._pull()

        posted.assert_not_called()
        self.assertEqual(response.status_code, 422, response.content[:300])
        self.assertEqual(
            self._rows().count(), 0,
            "a pull that never left the server was filed in the audit trail",
        )

    def test_the_rep_is_still_told_why(self):
        self.user.first_name = "PORFIRIO/TUBENS"
        self.user.save(update_fields=["first_name"])
        with patch("sales_app.utils.prefi.client.requests.post"):
            body = self._pull().json()
        self.assertIn("two names in one field", body.get("error", ""))

    def test_a_vendor_refusal_is_still_recorded_as_a_failure(self):
        """The other half. A refusal that came back from Pre-Fi IS a
        transaction, and removing it from the trail would be the worse bug."""
        class _Resp:
            status_code = 200

            def json(self):
                return {"Status": "Failure", "Errors": ["SSN is required"]}

            def raise_for_status(self):
                return None

        with patch("sales_app.utils.prefi.client.requests.post",
                   lambda url, **kw: _Resp()):
            response = self._pull()

        self.assertEqual(response.status_code, 422)
        self.assertEqual(self._rows().count(), 1)
        self.assertEqual(self._rows().get().status, "Failure")
