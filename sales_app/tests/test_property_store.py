"""One place fetches a PropertyDetail payload and persists it.

Extracted from fetch_property_data's inline loop so the portal views can
reuse it. TestCase, not SimpleTestCase: PropertyRecord is managed=True and
its table exists. Users is managed=False, so the user here is an unsaved
in-memory instance -- nothing in this module touches the vendor or the
users table.
"""

import json
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from sales_app.completeness.store import fetch_and_store, store_property_record
from sales_app.models import PropertyRecord, Users

FIXTURES = Path(__file__).parent / "fixtures"
HIT = json.loads((FIXTURES / "property_detail_hit.json").read_text(encoding="utf-8"))
NOT_FOUND = json.loads(
    (FIXTURES / "property_detail_not_found.json").read_text(encoding="utf-8")
)


def build_user(user_id=770001):
    return Users(
        user_id=user_id,
        first_name="QUINN",
        last_name="SAMPLE",
        address="1 EXAMPLE ST",
        city="SAN DIEGO",
        state="CA",
        zip_code="92101",
    )


class StorePropertyRecordTests(TestCase):
    def test_a_hit_is_stored_with_its_whole_payload(self):
        record = store_property_record(build_user(), HIT)
        self.assertEqual(record.outcome, PropertyRecord.Outcome.HIT)
        self.assertEqual(record.payload, HIT)
        self.assertEqual(record.address_used, "1 EXAMPLE ST, SAN DIEGO CA 92101")

    def test_a_leading_zero_zip_is_recorded_the_way_the_vendor_was_called(self):
        """EXSTNGIMPL-325 B8. users.zip_code is an integer column, so a ZIP
        beginning 0 reads back as four digits. fetch_property_detail_api calls
        the vendor with the FORMATTED ZIP, so recording the raw one would make
        address_used disagree with the request it claims to describe -- for
        8,397 clients. Reading it raw here would silently undo that fix for
        every caller, because this is now the only write path.
        """
        user = build_user(user_id=770002)
        user.zip_code = 1234
        record = store_property_record(user, HIT)
        self.assertEqual(record.address_used, "1 EXAMPLE ST, SAN DIEGO CA 01234")

    def test_a_second_store_overwrites_rather_than_duplicating(self):
        store_property_record(build_user(), HIT)
        store_property_record(build_user(), HIT)
        self.assertEqual(PropertyRecord.objects.filter(user_id=770001).count(), 1)

    def test_fetched_at_moves_forward_on_the_update_path(self):
        first = store_property_record(build_user(), HIT)
        stale = timezone.now() - timezone.timedelta(days=30)
        PropertyRecord.objects.filter(pk=first.pk).update(fetched_at=stale)
        second = store_property_record(build_user(), HIT)
        self.assertGreater(second.fetched_at, stale)

    def test_a_miss_is_stored_too_so_we_do_not_re_call_forever(self):
        record = store_property_record(build_user(), NOT_FOUND)
        self.assertEqual(record.outcome, PropertyRecord.Outcome.NOT_FOUND)

    def test_an_error_does_not_wipe_previously_stored_deed_data(self):
        stored = store_property_record(build_user(), HIT)
        self.assertIsNotNone(stored.lender_name)
        store_property_record(build_user(), None)
        record = PropertyRecord.objects.get(user_id=770001)
        self.assertEqual(record.outcome, PropertyRecord.Outcome.ERROR)
        self.assertEqual(record.lender_name, stored.lender_name)
        self.assertTrue(record.name_confirmed)

    def test_a_not_found_does_clear_stale_deed_data(self):
        store_property_record(build_user(), HIT)
        store_property_record(build_user(), NOT_FOUND)
        record = PropertyRecord.objects.get(user_id=770001)
        self.assertIsNone(record.lender_name)


class FetchAndStoreTests(TestCase):
    @patch("sales_app.completeness.store.fetch_property_detail_api")
    def test_it_fetches_then_stores(self, fetch):
        fetch.return_value = HIT
        record = fetch_and_store(build_user(), caller="page_view")
        self.assertEqual(record.outcome, PropertyRecord.Outcome.HIT)
        self.assertEqual(PropertyRecord.objects.filter(user_id=770001).count(), 1)

    @patch("sales_app.completeness.store.fetch_property_detail_api")
    def test_the_caller_is_passed_through_to_the_ledger(self, fetch):
        fetch.return_value = HIT
        fetch_and_store(build_user(), caller="backfill")
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.kwargs["caller"], "backfill")

    @patch("sales_app.completeness.store.fetch_property_detail_api")
    def test_a_none_payload_is_stored_as_an_error_not_crashed_on(self, fetch):
        fetch.return_value = None
        record = fetch_and_store(build_user(), caller="page_view")
        self.assertEqual(record.outcome, PropertyRecord.Outcome.ERROR)
        self.assertIsNone(record.payload)
