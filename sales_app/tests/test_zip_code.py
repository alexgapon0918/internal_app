"""EXSTNGIMPL-323: ZIP codes keep leading zeros end-to-end."""

from decimal import Decimal

from django.db import connection
from django.template import Context, Template
from django.test import SimpleTestCase, TestCase

from sales_app.models import Users
from sales_app.utils.fields import ZipCodeField
from sales_app.utils.zip_code import (
    InvalidZipCode,
    format_zip_code,
    is_truncated_zip,
    parse_zip_for_storage,
    resolve_padded_zip,
    zip_dedup_keys,
    zip_digits,
)


class ZipCodeUtilsTests(SimpleTestCase):
    def test_leading_zero_round_trip_for_storage(self):
        self.assertEqual(parse_zip_for_storage("01720"), "01720")
        self.assertEqual(parse_zip_for_storage("00601"), "00601")

    def test_double_leading_zero_preserves_on_format(self):
        self.assertEqual(format_zip_code("00601"), "00601")
        self.assertEqual(format_zip_code(601), "00601")

    def test_single_leading_zero_preserves_on_format(self):
        self.assertEqual(format_zip_code("01720"), "01720")
        self.assertEqual(format_zip_code(1720), "01720")
        self.assertEqual(format_zip_code("1720"), "01720")

    def test_float_dump_does_not_become_ohio_zip(self):
        """str(1720.0) is '1720.0'; digit-scraping that would yield '17200'."""
        self.assertEqual(zip_digits(1720.0), "1720")
        self.assertEqual(zip_digits("1720.0"), "1720")
        self.assertEqual(zip_digits(Decimal("1720.0")), "1720")
        self.assertEqual(zip_digits(601.0), "601")
        self.assertNotEqual(zip_digits(1720.0), "17200")
        self.assertNotEqual(format_zip_code(1720.0), "17200")
        with self.assertRaises(InvalidZipCode):
            parse_zip_for_storage(1720.0)
        with self.assertRaises(InvalidZipCode):
            parse_zip_for_storage("1720.0")

    def test_numeric_coercion_does_not_use_int_for_storage_of_full_zip(self):
        # Full 5-digit values that happen to arrive as int still stringify
        # without loss (no leading zero to keep).
        self.assertEqual(parse_zip_for_storage(19047), "19047")
        self.assertEqual(zip_digits(19047), "19047")

    def test_truncated_zip_rejected_on_ingest(self):
        with self.assertRaises(InvalidZipCode):
            parse_zip_for_storage("1720")
        with self.assertRaises(InvalidZipCode):
            parse_zip_for_storage(601)
        with self.assertRaises(InvalidZipCode):
            parse_zip_for_storage("601")

    def test_blank_zip_allowed(self):
        self.assertIsNone(parse_zip_for_storage(""))
        self.assertIsNone(parse_zip_for_storage(None))
        self.assertIsNone(parse_zip_for_storage("   "))

    def test_zip_plus_four_keeps_first_five(self):
        self.assertEqual(parse_zip_for_storage("01720-1234"), "01720")
        self.assertEqual(format_zip_code("017201234"), "01720-1234")

    def test_is_truncated(self):
        self.assertTrue(is_truncated_zip("1720"))
        self.assertTrue(is_truncated_zip(601))
        self.assertFalse(is_truncated_zip("01720"))
        self.assertFalse(is_truncated_zip(""))

    def test_resolve_padded_zip_requires_zcta_state_match(self):
        zcta = {("01720", "MA"): "017", ("00601", "PR"): "001"}
        self.assertEqual(resolve_padded_zip("1720", "MA", zcta), "01720")
        self.assertEqual(resolve_padded_zip(601, "PR", zcta), "00601")
        # Wrong state → do not blind-pad into storage
        self.assertIsNone(resolve_padded_zip("1720", "TX", zcta))
        self.assertIsNone(resolve_padded_zip("1720", "MA", {}))

    def test_zip_dedup_keys_match_truncated_and_padded(self):
        keys = set(zip_dedup_keys("01720"))
        self.assertIn("01720", keys)
        self.assertIn("1720", keys)
        self.assertNotIn("17200", keys)
        self.assertEqual(set(zip_dedup_keys("1720")), keys)
        self.assertEqual(set(zip_dedup_keys("00601")), {"00601", "0601", "601"})


class ZipCodeFieldTests(SimpleTestCase):
    def test_prep_value_accepts_full_five_digit_zips(self):
        field = ZipCodeField()
        self.assertEqual(field.get_prep_value("01720"), "01720")
        self.assertEqual(field.get_prep_value(19047), "19047")
        self.assertEqual(field.get_prep_value("01720-1234"), "01720")
        self.assertIsNone(field.get_prep_value(None))
        self.assertIsNone(field.get_prep_value(""))

    def test_write_boundary_rejects_truncated_and_float_dumps(self):
        """Moved from get_prep_value to get_db_prep_save.

        The guarantee is unchanged -- ingest still cannot store a 1-4 digit ZIP
        -- but get_prep_value is also the lookup boundary, and refusing there
        broke every dedup query that names a legacy truncated row (see
        ZipDedupLookupTests). get_db_prep_save is the boundary .save(),
        .update() and bulk_create() all pass through.
        """
        field = ZipCodeField()
        for bad in (1720.0, "1720.0", "1720", 601):
            with self.subTest(value=bad), self.assertRaises(InvalidZipCode):
                field.get_db_prep_save(bad, connection)

    def test_lookup_boundary_tolerates_the_same_values(self):
        field = ZipCodeField()
        self.assertEqual(field.get_prep_value("1720"), "1720")
        self.assertEqual(field.get_prep_value(601), "601")
        self.assertEqual(field.get_prep_value(1720.0), "1720")
        self.assertNotEqual(field.get_prep_value(1720.0), "17200")


class ZipDedupLookupTests(TestCase):
    """A dedup lookup must be able to name the truncated rows it exists to find.

    8,396 prod rows hold a 1-4 digit ZIP: users.zip_code is an INTEGER column,
    so every leading zero was lost on ingest (08234 -> 8234). zip_dedup_keys
    emits those legacy aliases on purpose. Rejecting them at get_prep_value --
    which lookups route through as well as writes -- turned the dedup check in
    save_user_edit_view / save_new_client_view into an exception, so a rep
    editing any Northeast or PR client got "An error occurred: ZIP code must
    be exactly 5 digits" and could not save at all, however good their input.
    """

    def test_a_lookup_may_reference_a_truncated_legacy_zip(self):
        keys = zip_dedup_keys("08234")
        self.assertIn("8234", keys, "the legacy alias is the point of this list")
        self.assertEqual(Users.objects.filter(zip_code__in=keys).count(), 0)

    def test_writing_a_truncated_zip_is_still_refused(self):
        """Relaxing the lookup must not open the write path ingest bypasses."""
        with self.assertRaises(InvalidZipCode):
            Users.objects.create(
                user_id=910001, first_name="A", last_name="B", zip_code="8234"
            )

    def test_updating_to_a_truncated_zip_is_still_refused(self):
        Users.objects.create(
            user_id=910002, first_name="A", last_name="B", zip_code="08234"
        )
        with self.assertRaises(InvalidZipCode):
            Users.objects.filter(user_id=910002).update(zip_code="8234")


class FormatZipTemplateFilterTests(SimpleTestCase):
    def test_filter_pads_truncated_values(self):
        tpl = Template("{% load filters %}{{ z|format_zip }}")
        self.assertEqual(tpl.render(Context({"z": "1720"})), "01720")
        self.assertEqual(tpl.render(Context({"z": 601})), "00601")
        self.assertEqual(tpl.render(Context({"z": "01720"})), "01720")
        self.assertEqual(tpl.render(Context({"z": 1720.0})), "01720")
        self.assertNotEqual(tpl.render(Context({"z": 1720.0})), "17200")
