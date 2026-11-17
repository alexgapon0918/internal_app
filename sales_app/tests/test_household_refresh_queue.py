"""EXSTNGIMPL-330 step 1: flag a newly linked household as needing a refresh.

Linking two people declares that one loan appears on two credit files. Those
files sit a median 118 days apart, and that gap is the whole reason the two
spouses' mortgage balances disagree -- so the moment we link a pair is the
moment their data should be re-pulled onto a single date.

This does NOT pull. A pull is a billed credit inquiry on someone who may not be
on the call, and the consent question (ticket comment 17078) is unanswered. A
management command firing inquiries as a side effect would be indefensible.

So linking only records `refresh_requested_at`. Whether the request is still
OUTSTANDING is computed, never stored: a household stops needing a refresh once
BOTH members carry a `data_as_of` at or after the request. That makes the flag
self-clearing -- there is no second write to forget, and no queue that drifts
out of step with the data it describes.

Scope: NEW links only. The 15,584 already-linked households stay NULL. Clearing
that backlog is the campaign (~23,248 inquiries), a business decision, not this.
"""

from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django_otp.plugins.otp_totp.models import TOTPDevice

from auth_app.models import InternalUser
from sales_app.models import FinancialStatus, Household
from sales_app.tests.test_household_linking import (
    _current_financial_status_id,
    make_client,
)
from sales_app.utils.household import refresh_is_outstanding


class TestRefreshIsOutstanding(TestCase):
    """The pure rule. No database, no ORM -- utils/household.py stays clean."""

    def setUp(self):
        self.requested = timezone.now()
        self.before = (self.requested - timedelta(days=30)).date()
        self.after = (self.requested + timedelta(days=1)).date()

    def test_a_household_never_flagged_is_not_outstanding(self):
        self.assertFalse(refresh_is_outstanding(None, [self.after, self.after]))

    def test_flagged_and_neither_side_refreshed_is_outstanding(self):
        self.assertTrue(refresh_is_outstanding(self.requested, [None, None]))

    def test_one_side_refreshed_is_still_outstanding(self):
        """Half a household on today's data is exactly the bug being fixed.

        One spouse current and the other months old is what makes the two
        mortgage balances disagree, so this must NOT count as satisfied.
        """
        self.assertTrue(refresh_is_outstanding(self.requested, [self.after, None]))

    def test_both_sides_refreshed_after_the_request_satisfies_it(self):
        self.assertFalse(
            refresh_is_outstanding(self.requested, [self.after, self.after])
        )

    def test_a_refresh_on_the_request_date_itself_counts(self):
        """Same-day is the goal, not a near miss."""
        same_day = self.requested.date()
        self.assertFalse(
            refresh_is_outstanding(self.requested, [same_day, same_day])
        )

    def test_a_refresh_predating_the_request_does_not_count(self):
        """An old pull is what we are trying to replace, not evidence against it."""
        self.assertTrue(
            refresh_is_outstanding(self.requested, [self.before, self.before])
        )

    def test_a_household_with_no_members_is_not_outstanding(self):
        """Nothing to refresh. Guards the empty-list edge rather than all()'ing True."""
        self.assertFalse(refresh_is_outstanding(self.requested, []))


class TestLinkingFlagsTheHousehold(TestCase):
    def setUp(self):
        make_client(97000, "John", "Smith", "12 Cedar Way", "92101", "Jane")
        make_client(97001, "Jane", "Smith", "12 Cedar Way", "92101", "John")

    def _link(self):
        call_command("link_households", stdout=StringIO())

    def test_a_newly_linked_household_is_flagged(self):
        before = timezone.now()
        self._link()
        household = Household.objects.get()
        self.assertIsNotNone(household.refresh_requested_at)
        self.assertGreaterEqual(household.refresh_requested_at, before)

    def test_linking_does_not_pull_anything(self):
        """The flag is the whole point: a batch command must not buy inquiries.

        If link_households ever gains a pull, this fails -- PreFiPrequalification
        is the FCRA record written on every attempt that reaches the vendor.
        """
        from sales_app.models import PreFiPrequalification

        self._link()
        self.assertFalse(
            PreFiPrequalification.objects.filter(
                user_id__in=[97000, 97001]
            ).exists()
        )

    def test_a_dry_run_flags_nothing(self):
        call_command("link_households", "--dry-run", stdout=StringIO())
        self.assertFalse(
            Household.objects.filter(refresh_requested_at__isnull=False).exists()
        )

    def test_rerunning_the_linker_does_not_restamp_an_existing_household(self):
        """Re-stamping would resurrect a request a rep has already satisfied."""
        self._link()
        household = Household.objects.get()
        original = household.refresh_requested_at

        self._link()

        household.refresh_from_db()
        self.assertEqual(household.refresh_requested_at, original)

    def test_the_flag_clears_once_both_members_are_refreshed(self):
        self._link()
        household = Household.objects.get()
        as_of = (household.refresh_requested_at + timedelta(days=1)).date()
        for user_id in (97000, 97001):
            FinancialStatus.objects.filter(
                financial_status_id=_current_financial_status_id(user_id)
            ).update(data_as_of=as_of)

        dates = [as_of, as_of]
        self.assertFalse(
            refresh_is_outstanding(household.refresh_requested_at, dates)
        )

    def test_the_flag_stays_while_only_one_member_is_refreshed(self):
        self._link()
        household = Household.objects.get()
        as_of = (household.refresh_requested_at + timedelta(days=1)).date()
        FinancialStatus.objects.filter(
            financial_status_id=_current_financial_status_id(97000)
        ).update(data_as_of=as_of)

        self.assertTrue(
            refresh_is_outstanding(household.refresh_requested_at, [as_of, None])
        )


@override_settings(SECURE_SSL_REDIRECT=False)
class TestRefreshBadgeOnTheHouseholdPage(TestCase):
    """A flag nobody can see is a column, not a queue.

    The rep on the household page is the person who can act on it, so that is
    where the request has to surface.
    """

    databases = ["default", "for_auth"]

    def setUp(self):
        # Same auth/OTP scaffolding as the other household view tests --
        # SecurityMiddleware 301s an unauthenticated request before the view runs.
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)

        self.rep = InternalUser.objects.create_user(
            username="rep-refresh@example.com", password="test-pass-12345"
        )
        self.client.force_login(self.rep)
        device = TOTPDevice.objects.create(
            user=self.rep, name="default", confirmed=True
        )
        otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        otp_patch.start()
        self.addCleanup(otp_patch.stop)

        make_client(97100, "Mark", "Reyes", "40 Alder Ct", "92101", "Ana")
        make_client(97101, "Ana", "Reyes", "40 Alder Ct", "92101", "Mark")
        call_command("link_households", stdout=StringIO())
        self.household = Household.objects.get()

    def _get(self):
        return self.client.get(
            reverse("household_view", args=[self.household.id])
        )

    def test_a_newly_linked_household_shows_the_badge(self):
        response = self._get()
        self.assertTrue(response.context["refresh_outstanding"])
        self.assertContains(response, "Both files need a fresh pull")

    def test_the_badge_goes_once_both_members_are_refreshed(self):
        as_of = (self.household.refresh_requested_at + timedelta(days=1)).date()
        for user_id in (97100, 97101):
            FinancialStatus.objects.filter(
                financial_status_id=_current_financial_status_id(user_id)
            ).update(data_as_of=as_of)

        response = self._get()
        self.assertFalse(response.context["refresh_outstanding"])
        self.assertNotContains(response, "Both files need a fresh pull")

    def test_the_badge_stays_when_only_one_member_is_refreshed(self):
        as_of = (self.household.refresh_requested_at + timedelta(days=1)).date()
        FinancialStatus.objects.filter(
            financial_status_id=_current_financial_status_id(97100)
        ).update(data_as_of=as_of)

        response = self._get()
        self.assertTrue(response.context["refresh_outstanding"])

    def test_a_household_linked_before_this_existed_shows_no_badge(self):
        """The 15,584 existing households must not all light up at once.

        Their backlog is the campaign, not this. Flooding every household page
        with a call to action nobody has budgeted for would make the badge
        meaningless on the pairs that genuinely are new.
        """
        Household.objects.filter(pk=self.household.pk).update(
            refresh_requested_at=None
        )
        response = self._get()
        self.assertFalse(response.context["refresh_outstanding"])
