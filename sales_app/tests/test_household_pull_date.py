"""The date a rep sees next to each spouse's figures on the household page.

"Last Pull" read PreFiPrequalification, which is empty for 15,580 of the
15,584 linked households, so the card rendered an em dash. A rep was shown two
different mortgage balances with nothing on the page explaining why they
differ -- and the answer is almost always that the two files were captured
months apart. The saved entries carry their own capture date, so a household
with data on file can always say when that data arrived.
"""

from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django_otp.plugins.otp_totp.models import TOTPDevice

from auth_app.models import InternalUser
from sales_app.models import Household, PreFiPrequalification, SoftPullEntry
from sales_app.tests.test_household_linking import (
    _current_financial_status_id,
    make_client,
)


@override_settings(SECURE_SSL_REDIRECT=False)
class TestHouseholdLastPullDate(TestCase):
    databases = ["default", "for_auth"]

    def setUp(self):
        # Same auth/OTP boilerplate as the other household view tests --
        # SecurityMiddleware 301s an unauthenticated request before the view
        # ever runs.
        self.debug_patch = patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        self.rep = InternalUser.objects.create_user(
            username="rep-pulldate@example.com", password="test-pass-12345"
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

        make_client(96000, "John", "Smith", "800 Union St", "92101", "Jane")
        make_client(96001, "Jane", "Smith", "800 Union St", "92101", "John")
        call_command("link_households", stdout=StringIO())
        self.household = Household.objects.get()

    def _seed_entry(self, user_id, captured_at, lender="SAMPLE LENDER"):
        row = SoftPullEntry.objects.create(
            user_id=user_id,
            user_fin_id=_current_financial_status_id(user_id),
            category="mortgage",
            lender=lender,
            balance_amount=Decimal("269587.00"),
            payment_amount=Decimal("2091.47"),
            flag_for_including=True,
        )
        # created_at is auto_now_add, so it has to be forced after the fact.
        SoftPullEntry.objects.filter(pk=row.pk).update(created_at=captured_at)
        return row

    def _members(self):
        response = self.client.get(
            reverse("household_view", args=[self.household.id])
        )
        self.assertEqual(response.status_code, 200)
        return {m["user_id"]: m for m in response.context["members"]}

    def test_a_member_with_saved_entries_shows_when_they_were_captured(self):
        captured = timezone.now() - timedelta(days=118)
        self._seed_entry(96000, captured)

        members = self._members()

        self.assertEqual(members[96000]["last_pull_at"], captured)

    def test_the_two_spouses_can_show_different_dates(self):
        # The whole point: 118 days between the two files is the reason their
        # balances disagree, and the rep needs to be able to see it.
        older = timezone.now() - timedelta(days=118)
        newer = timezone.now() - timedelta(days=2)
        self._seed_entry(96000, older)
        self._seed_entry(96001, newer)

        members = self._members()

        self.assertEqual(members[96000]["last_pull_at"], older)
        self.assertEqual(members[96001]["last_pull_at"], newer)

    def test_the_most_recent_entry_dates_the_member(self):
        old = timezone.now() - timedelta(days=200)
        recent = timezone.now() - timedelta(days=5)
        self._seed_entry(96000, old, lender="FIRST LENDER")
        self._seed_entry(96000, recent, lender="SECOND LENDER")

        members = self._members()

        self.assertEqual(members[96000]["last_pull_at"], recent)

    def test_a_real_prefi_pull_still_wins_over_the_entry_date(self):
        # A Pre-Fi row is a direct record of the inquiry; an entry's created_at
        # is only the moment a rep pressed Save. Prefer the real one.
        pulled = timezone.now() - timedelta(days=30)
        self._seed_entry(96000, timezone.now() - timedelta(days=3))
        row = PreFiPrequalification.objects.create(
            user_id=96000,
            requested_by=self.rep.get_username(),
            consent_ip="203.0.113.7",
            consent_date=pulled,
            status="Success",
        )
        PreFiPrequalification.objects.filter(pk=row.pk).update(created_at=pulled)

        members = self._members()

        self.assertEqual(members[96000]["last_pull_at"], pulled)

    def test_a_member_with_no_data_at_all_still_has_no_date(self):
        # Nothing to date. The em dash is correct here and must stay.
        members = self._members()

        self.assertIsNone(members[96000]["last_pull_at"])
        self.assertIsNone(members[96001]["last_pull_at"])


@override_settings(SECURE_SSL_REDIRECT=False)
class TestHouseholdDataAsOf(TestHouseholdLastPullDate):
    """EXSTNGIMPL-330: the date that dates the BALANCES, not the soft-pull rows.

    "Last Pull" describes soft_pull_entries, which 15,492 of 15,584 households
    have on neither side. The figures those households actually carry live on
    financial_status, and until data_as_of there was no field on the page that
    dated them -- which is what George asked for in comment 17079.

    Inherits the auth/OTP/household fixture above rather than repeating it.
    """

    def test_a_never_refreshed_member_reports_the_import_vintage(self):
        """NULL data_as_of must render as the import date, labelled as such.

        This is the 99.4% case. The card has to say something true about where
        the numbers came from, and "we have never refreshed this" is the truth.
        """
        members = self._members()

        self.assertIsNone(members[96000]["data_as_of"])
        self.assertIsNotNone(members[96000]["created_at"])

    def test_a_refreshed_member_reports_the_refresh_date(self):
        from datetime import date

        from sales_app.models import FinancialStatus

        FinancialStatus.objects.filter(
            financial_status_id=_current_financial_status_id(96000)
        ).update(data_as_of=date(2026, 9, 9))

        members = self._members()

        self.assertEqual(members[96000]["data_as_of"], date(2026, 9, 9))

    def test_the_two_spouses_can_report_different_as_of_dates(self):
        """The whole point of the field, on the page it was asked for.

        Two spouses whose balances were captured months apart must be able to
        say so, so a rep reading two disagreeing mortgage figures can see why
        instead of assuming one of them is wrong.
        """
        from datetime import date

        from sales_app.models import FinancialStatus

        FinancialStatus.objects.filter(
            financial_status_id=_current_financial_status_id(96000)
        ).update(data_as_of=date(2026, 3, 1))
        FinancialStatus.objects.filter(
            financial_status_id=_current_financial_status_id(96001)
        ).update(data_as_of=date(2026, 7, 1))

        members = self._members()

        self.assertEqual(members[96000]["data_as_of"], date(2026, 3, 1))
        self.assertEqual(members[96001]["data_as_of"], date(2026, 7, 1))

    def test_the_card_renders_the_refresh_wording(self):
        from datetime import date

        from sales_app.models import FinancialStatus

        FinancialStatus.objects.filter(
            financial_status_id=_current_financial_status_id(96000)
        ).update(data_as_of=date(2026, 9, 9))

        response = self.client.get(
            reverse("household_view", args=[self.household.id])
        )
        self.assertContains(response, "Refreshed")

    def test_the_card_renders_the_import_wording_when_never_refreshed(self):
        response = self.client.get(
            reverse("household_view", args=[self.household.id])
        )
        self.assertContains(response, "From import")
