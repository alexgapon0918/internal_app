"""The three sidecar tables.

TestCase, not SimpleTestCase: unlike Users and FinancialStatus these are
managed=True, so the test runner creates them and real ORM writes work.

They are sidecars keyed by a plain integer, following PreFiPrequalification --
there is no ForeignKey to users because that table is managed=False and Django
cannot enforce the constraint from here.
"""

from decimal import Decimal

from django.db import IntegrityError
from django.test import TestCase
from django.utils import timezone

from sales_app.models import ApiCallLedger, CompletenessSnapshot, PropertyRecord


class PropertyRecordTests(TestCase):
    def test_stores_a_hit_with_extracted_columns(self):
        record = PropertyRecord.objects.create(
            user_id=97513,
            address_used="30485 RIVER POINTE TRL, UNDERWOOD MN 56586",
            outcome=PropertyRecord.Outcome.HIT,
            payload={"data": {"currentMortgages": [{"lenderName": "UMC MORTGAGE"}]}},
            lender_name="UMC MORTGAGE",
            interest_rate=Decimal("4.250"),
            loan_amount=Decimal("254000.00"),
            term_months=360,
            name_confirmed=True,
            fetched_at=timezone.now(),
        )
        self.assertEqual(
            PropertyRecord.objects.get(pk=record.pk).lender_name, "UMC MORTGAGE"
        )

    def test_raw_payload_survives_a_round_trip(self):
        """A field we did not extract must be a migration later, not a re-fetch."""
        PropertyRecord.objects.create(
            user_id=1,
            address_used="X",
            outcome=PropertyRecord.Outcome.HIT,
            payload={"data": {"unexpected": {"nested": [1, 2, 3]}}},
            fetched_at=timezone.now(),
        )
        stored = PropertyRecord.objects.get(user_id=1)
        self.assertEqual(stored.payload["data"]["unexpected"]["nested"], [1, 2, 3])

    def test_one_record_per_user(self):
        PropertyRecord.objects.create(
            user_id=42, address_used="X", outcome="hit", fetched_at=timezone.now()
        )
        with self.assertRaises(IntegrityError):
            PropertyRecord.objects.create(
                user_id=42, address_used="Y", outcome="hit", fetched_at=timezone.now()
            )

    def test_name_confirmed_defaults_to_false(self):
        """Fails closed: an unconfirmed record must never reach the profile."""
        record = PropertyRecord.objects.create(
            user_id=7, address_used="X", outcome="hit", fetched_at=timezone.now()
        )
        self.assertFalse(record.name_confirmed)

    def test_fetched_at_defaults_to_now_on_create(self):
        """Omitting fetched_at on create must not raise -- it should stamp now()."""
        before = timezone.now()
        record = PropertyRecord.objects.create(
            user_id=9, address_used="X", outcome="hit"
        )
        after = timezone.now()
        self.assertGreaterEqual(record.fetched_at, before)
        self.assertLessEqual(record.fetched_at, after)

    def test_update_or_create_that_omits_fetched_at_leaves_it_stale(self):
        """DOCUMENTS THE HAZARD: the model default only fires on INSERT.

        update_or_create()'s UPDATE branch does a plain SQL UPDATE with only
        the fields named in `defaults` -- it never re-applies field defaults.
        So a re-fetch whose `defaults` dict omits `fetched_at` succeeds
        silently and leaves the original, now-stale timestamp in place. Every
        writer of this table MUST pass `fetched_at` explicitly, every time,
        or the row re-selects by cooldown age and gets re-fetched forever.
        """
        stale_time = timezone.now() - timezone.timedelta(days=30)
        record = PropertyRecord.objects.create(
            user_id=10,
            address_used="X",
            outcome="hit",
            fetched_at=stale_time,
        )

        PropertyRecord.objects.update_or_create(
            user_id=10,
            defaults={"outcome": "no_mortgage"},  # fetched_at omitted, on purpose
        )

        record.refresh_from_db()
        self.assertEqual(record.outcome, "no_mortgage")
        self.assertEqual(
            record.fetched_at,
            stale_time,
            "fetched_at did not advance -- this is the hazard, not a passing case",
        )

    def test_a_miss_is_recorded_too(self):
        """Not storing misses means paying for the same nothing every month."""
        PropertyRecord.objects.create(
            user_id=8,
            address_used="1 NOWHERE RD",
            outcome=PropertyRecord.Outcome.NOT_FOUND,
            fetched_at=timezone.now(),
        )
        self.assertEqual(PropertyRecord.objects.filter(outcome="not_found").count(), 1)


class ApiCallLedgerTests(TestCase):
    def test_records_a_call(self):
        ApiCallLedger.objects.create(
            caller=ApiCallLedger.Caller.BACKFILL,
            user_id=97513,
            outcome="hit",
            called_at=timezone.now(),
        )
        self.assertEqual(ApiCallLedger.objects.count(), 1)

    def test_endpoint_defaults_to_property_detail(self):
        entry = ApiCallLedger.objects.create(
            caller=ApiCallLedger.Caller.PAGE_VIEW, called_at=timezone.now()
        )
        self.assertEqual(entry.endpoint, "PropertyDetail")

    def test_user_id_is_optional(self):
        """A page view we cannot attribute still consumed an allowance call."""
        ApiCallLedger.objects.create(
            caller=ApiCallLedger.Caller.OTHER, called_at=timezone.now()
        )
        self.assertEqual(ApiCallLedger.objects.count(), 1)


class CompletenessSnapshotTests(TestCase):
    def test_stores_one_row_per_field_per_run(self):
        run_at = timezone.now()
        CompletenessSnapshot.objects.create(
            run_at=run_at,
            field_key="mortgage.lender",
            ok=198108,
            missing=27354,
            suspect=0,
        )
        CompletenessSnapshot.objects.create(
            run_at=run_at, field_key="mortgage.rate", ok=214285, missing=1, suspect=0
        )
        self.assertEqual(CompletenessSnapshot.objects.filter(run_at=run_at).count(), 2)
