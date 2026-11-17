"""The DNC blacklist table (EXSTNGIMPL-265)."""

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from sales_app.dnc import add_to_blacklist
from sales_app.models import DncBlacklist, Users


class DncBlacklistModelTests(TestCase):
    def test_stores_a_person_with_no_client_row(self):
        """A cold caller who was never imported must still be addable."""
        row = DncBlacklist.objects.create(
            first_name="John",
            last_name="Rodier",
            phone_normalized="7328014045",
            reason=DncBlacklist.Reason.SALES_CALL,
            added_by="zaur",
        )
        self.assertIsNone(row.source_user_id)
        self.assertIsNotNone(row.added_at)

    def test_rejects_a_row_with_no_usable_key(self):
        """A row we can never match on is not a DNC record, it is a note."""
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                DncBlacklist.objects.create(
                    notes="someone called, did not catch the name",
                    reason=DncBlacklist.Reason.SALES_CALL,
                    added_by="zaur",
                )

    def test_name_and_zip_alone_is_a_usable_key(self):
        row = DncBlacklist.objects.create(
            first_name="Joshua",
            last_name="Barrington",
            zip_code="07762",
            reason=DncBlacklist.Reason.PORTAL_REQUEST,
            added_by="zaur",
        )
        self.assertEqual(row.name_zip_key, "JOSHUA|BARRINGTON|07762")

    def test_accepts_a_legacy_truncated_zip(self):
        """zip_code is a plain CharField, deliberately, not ZipCodeField.

        ZipCodeField refuses to store a 1-4 digit ZIP. Production still holds
        rows that predate that guard -- Scott Barrington's is `7762` -- and
        copying such a client onto the blacklist must not raise. The padding
        that makes it comparable happens in name_zip_key, at match time.
        """
        row = DncBlacklist.objects.create(
            first_name="Scott",
            last_name="Barrington",
            zip_code="7762",
            reason=DncBlacklist.Reason.PORTAL_REQUEST,
            added_by="zaur",
        )
        row.refresh_from_db()
        self.assertEqual(row.zip_code, "7762")
        self.assertEqual(row.name_zip_key, "SCOTT|BARRINGTON|07762")

    def test_active_excludes_removed_rows(self):
        kept = DncBlacklist.objects.create(
            phone_normalized="7328014045",
            reason=DncBlacklist.Reason.SALES_CALL,
            added_by="zaur",
        )
        DncBlacklist.objects.create(
            phone_normalized="9995551234",
            reason=DncBlacklist.Reason.SALES_CALL,
            added_by="zaur",
            removed_at=timezone.now(),
            removed_by="zaur",
            removal_reason="wrong number reported",
        )
        active = list(DncBlacklist.objects.active())
        self.assertEqual([r.pk for r in active], [kept.pk])

    def test_a_removed_row_is_still_on_file(self):
        """Removal is an audit event, not a deletion."""
        DncBlacklist.objects.create(
            phone_normalized="9995551234",
            reason=DncBlacklist.Reason.SALES_CALL,
            added_by="zaur",
            removed_at=timezone.now(),
            removed_by="zaur",
            removal_reason="wrong number reported",
        )
        self.assertEqual(DncBlacklist.objects.count(), 1)


class AddToBlacklistTests(TestCase):
    def _user(self):
        # ZIP is a full five digits here because ZipCodeField.get_db_prep_save
        # refuses a truncated one -- a live client row cannot carry `7762`
        # going forward. The legacy-truncated case is covered directly in
        # DncBlacklistModelTests.test_accepts_a_legacy_truncated_zip, because
        # the blacklist must still accept one copied off an older row.
        return Users.objects.create(
            user_id=999001,
            first_name="Scott",
            last_name="Barrington",
            email="Scott356618@GMail.com",
            phone_number="+17328014045",
            address="1 Main St",
            city="Wall Township",
            state="NJ",
            zip_code="07762",
        )

    def test_copies_a_client_and_normalizes_every_key(self):
        row = add_to_blacklist(
            self._user(),
            reason=DncBlacklist.Reason.PORTAL_REQUEST,
            added_by="zaur",
            notes="asked on the call",
        )
        self.assertEqual(row.phone_normalized, "7328014045")
        self.assertEqual(row.phone_raw, "+17328014045")
        self.assertEqual(row.email, "scott356618@gmail.com")
        self.assertEqual(row.source_user_id, 999001)
        self.assertEqual(row.name_zip_key, "SCOTT|BARRINGTON|07762")
        self.assertEqual(row.notes, "asked on the call")

    def test_is_idempotent_on_the_same_client(self):
        """A rep who deletes, re-imports and deletes again gets one row."""
        user = self._user()
        first = add_to_blacklist(
            user, reason=DncBlacklist.Reason.PORTAL_REQUEST, added_by="zaur"
        )
        second = add_to_blacklist(
            user, reason=DncBlacklist.Reason.PORTAL_REQUEST, added_by="alexey"
        )
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(DncBlacklist.objects.count(), 1)

    def test_reinstates_a_previously_removed_person(self):
        """Asking again after a mistaken removal must put them back on."""
        user = self._user()
        row = add_to_blacklist(
            user, reason=DncBlacklist.Reason.PORTAL_REQUEST, added_by="zaur"
        )
        row.removed_at = timezone.now()
        row.removed_by = "zaur"
        row.removal_reason = "reported in error"
        row.save()

        again = add_to_blacklist(
            user, reason=DncBlacklist.Reason.SALES_CALL, added_by="zaur"
        )
        self.assertEqual(again.pk, row.pk)
        self.assertIsNone(again.removed_at)
        self.assertEqual(DncBlacklist.objects.active().count(), 1)

    def test_a_client_with_no_phone_is_still_captured_on_name_and_zip(self):
        """4,273 production clients have no phone at all."""
        user = Users.objects.create(
            user_id=999003,
            first_name="John",
            last_name="Rodier",
            phone_number="",
            email="",
            zip_code="07762",
        )
        row = add_to_blacklist(
            user, reason=DncBlacklist.Reason.SALES_CALL, added_by="zaur"
        )
        self.assertIsNone(row.phone_normalized)
        self.assertIsNone(row.email)
        self.assertEqual(row.name_zip_key, "JOHN|RODIER|07762")
