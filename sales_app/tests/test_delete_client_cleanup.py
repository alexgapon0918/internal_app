"""delete_client must purge PropertyRecord but retain ApiCallLedger.

PropertyRecord holds a raw RealEstateAPI PropertyDetail payload -- owner
names, deed records, a property valuation -- for a real person. It is not a
real FK to users (user_id is a plain IntegerField), so nothing cascades it
away when the Users row is deleted; delete_client must delete it by hand,
the same way it already does for SoftPullEntry.

ApiCallLedger rows must NOT be deleted: the vendor spend already happened
whether or not the client still exists, and removing those rows would
corrupt the monthly allowance count the ledger exists to produce.

This goes through the real view via the Django test client (not a direct
helper call) because delete_client is decorated with @login_required and
@permission_required('auth_app.can_delete_client', raise_exception=True),
and the two-factor middleware also gates every request. auth_app/tests.py
(RoleBasedPermissionsTests) is the precedent for force_login + a confirmed
TOTPDevice + patching sales_app.middleware.devices_for_user so the 2FA gate
passes. Two more workarounds are needed beyond that, both already
established in sales_app/tests/test_household_soft_pull.py and
test_household_linking.py: settings.SECURE_SSL_REDIRECT=True 301s every
plain-http test-client request before the view runs (overridden via
@override_settings), and auth_app.signals.log_user_login writes a NOT-NULL
ip_address on every user_logged_in signal while force_login's synthetic
request has no REMOTE_ADDR (worked around by patching the DEBUG constant
the signal binds at import).

databases = ['default', 'for_auth']: the InternalUser/Permission/TOTPDevice
rows live in 'for_auth' (see routers.db_router.AuthRouter), while
Users/FinancialStatus/PropertyRecord/ApiCallLedger live in 'default'.

Users and FinancialStatus are managed=False, so Django's test runner does
NOT create their tables -- this only works because keepdb=True runs against
isa_test_db, where both tables already exist (same as
test_household_linking.make_client). PropertyRecord and ApiCallLedger are
managed=True Django models with real migrations, so their tables are
created normally by the test runner.

Run this module by name; never run the full suite, which hangs in
test_database.
"""

from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django_otp.plugins.otp_totp.models import TOTPDevice
from unittest.mock import patch

from sales_app.models import ApiCallLedger, FinancialStatus, PropertyRecord, Users

AuthUser = get_user_model()


# settings.SECURE_SSL_REDIRECT is True for production, so SecurityMiddleware
# 301s every request the test client makes over plain http://testserver --
# before the view runs. Same override as TestHouseholdView in
# test_household_linking.py.
@override_settings(SECURE_SSL_REDIRECT=False)
class DeleteClientCleanupTests(TestCase):
    databases = ["default", "for_auth"]

    @classmethod
    def setUpTestData(cls):
        cls.user_id = 501001

        Users.objects.create(
            user_id=cls.user_id,
            first_name="PROP",
            last_name="RECORD",
            address="1 TEST LN",
            zip_code="56586",
            city="UNDERWOOD",
            state="MN",
            email="proprecord@example.com",
            phone_number="6195550100",
        )
        FinancialStatus.objects.create(
            user_id=cls.user_id,
            created_at=date.today(),
            new_term_with_goodloan=180,
            level=1,
            home_market_value=Decimal("300000.00"),
            purchase_price=Decimal("300000.00"),
        )

        cls.rep = AuthUser.objects.create_user(
            username="deleteclientrep",
            password="TestPass123!@#",
            email="deleteclientrep@example.com",
        )
        delete_perm = Permission.objects.get(codename="can_delete_client")
        cls.rep.user_permissions.add(delete_perm)

    def setUp(self):
        self.client = Client()

        PropertyRecord.objects.create(
            user_id=self.user_id,
            address_used="1 TEST LN, UNDERWOOD MN 56586",
            outcome=PropertyRecord.Outcome.HIT,
            payload={"data": {"owner": "PROP RECORD"}},
        )
        ApiCallLedger.objects.create(
            called_at=timezone.now(),
            endpoint="PropertyDetail",
            caller="page_view",
            user_id=self.user_id,
            outcome="hit",
        )

    def _delete_as_rep(self):
        # auth_app.signals.log_user_login writes a NOT-NULL ip_address on
        # every user_logged_in signal, and force_login builds a request with
        # no REMOTE_ADDR. The signal binds DEBUG at import, so the constant
        # is patched instead of the setting -- same workaround as
        # test_household_soft_pull.py / PrefiEndpointBase.
        with patch("auth_app.signals.DEBUG", True):
            device = TOTPDevice.objects.create(
                user=self.rep, name="default", confirmed=True
            )
            self.client.force_login(self.rep)
        with patch("sales_app.middleware.devices_for_user", return_value=[device]):
            return self.client.post(reverse("delete_client", args=[self.user_id]))

    def test_delete_client_purges_property_record(self):
        self.assertEqual(
            PropertyRecord.objects.filter(user_id=self.user_id).count(), 1
        )
        response = self._delete_as_rep()
        self.assertNotEqual(response.status_code, 403)
        self.assertEqual(
            PropertyRecord.objects.filter(user_id=self.user_id).count(), 0
        )

    def test_delete_client_retains_api_call_ledger(self):
        self.assertEqual(
            ApiCallLedger.objects.filter(user_id=self.user_id).count(), 1
        )
        response = self._delete_as_rep()
        self.assertNotEqual(response.status_code, 403)
        self.assertEqual(
            ApiCallLedger.objects.filter(user_id=self.user_id).count(), 1
        )
