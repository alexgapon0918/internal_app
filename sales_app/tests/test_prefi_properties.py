"""EXSTNGIMPL-313: the Pre-Fi property grouping, preserved.

`Properties[]` carries address, estimated value, estimated equity, owner names
and the loans recorded against each property. `mapping._open_loans()` iterates
it only to flatten the loans out, and only on the fallback path where the
credit report yielded no real-estate tradelines -- so every property-level
field is fetched, parsed and discarded on every soft pull.

The approved DSCR book needs exactly those fields, one row per property. These
tests cover extraction and persistence. Nothing here feeds a calculation.

docs/superpowers/specs/2026-09-01-dscr-property-entry-design.md
"""

import copy
import json
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase, TestCase

from sales_app.models import PropertyEntry
from sales_app.utils.prefi.properties import (
    compose_client_address,
    extract_properties,
    normalize_address,
    persist_property_entries,
)

FIXTURE = (
    Path(settings.BASE_DIR)
    / "sales_app"
    / "tests"
    / "fixtures"
    / "prefi_sample_response.json"
)


def _sample():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _two_property_payload():
    """The fixture's single property plus an investment property."""
    data = _sample()
    investment = copy.deepcopy(data["Properties"][0])
    investment.update(
        {
            "Address": "1428 Maple Ave\nColumbus, OH 43205",
            "EstimatedValue": 410000,
            "EstimatedEquity": 259000,
            "OwnerNames": "Bennett Property Group LLC",
            "PropertyType": "Single Family",
            "HOA": True,
        }
    )
    data["Properties"].append(investment)
    return data


class TestNormalizeAddress(SimpleTestCase):
    def test_collapses_case_punctuation_and_whitespace(self):
        self.assertEqual(
            normalize_address("14 Union St\nSan Diego, CA 92101"),
            "14 UNION ST SAN DIEGO CA 92101",
        )

    def test_two_spellings_of_one_address_agree(self):
        self.assertEqual(
            normalize_address("14 Union St\nSan Diego, CA 92101"),
            normalize_address("  14 union st   San Diego,  CA 92101 "),
        )

    def test_vendor_newline_matches_the_comma_form_held_on_file(self):
        """The case that made punctuation-stripping necessary.

        Pre-Fi separates street from city with a newline; users.address uses a
        comma. Matching the raw strings flags no primary residence at all.
        """
        self.assertEqual(
            normalize_address("14 Union St\nSan Diego, CA 92101"),
            normalize_address("14 Union St, San Diego, CA 92101"),
        )

    def test_different_properties_still_differ(self):
        self.assertNotEqual(
            normalize_address("14 Union St, San Diego, CA 92101"),
            normalize_address("16 Union St, San Diego, CA 92101"),
        )
        self.assertNotEqual(
            normalize_address("14 Union St, San Diego, CA 92101"),
            normalize_address("14 Union St, Sacramento, CA 95814"),
        )

    def test_street_suffix_forms_are_not_reconciled(self):
        """Documented limitation, pinned so nobody assumes otherwise.

        "St" vs "Street" needs a real address library. Guessing would silently
        merge distinct properties; not guessing produces a visibly missing
        primary flag instead, which is the safer way to be wrong.
        """
        self.assertNotEqual(
            normalize_address("14 Union St, San Diego, CA 92101"),
            normalize_address("14 Union Street, San Diego, CA 92101"),
        )

    def test_empty_input_is_empty(self):
        self.assertEqual(normalize_address(None), "")
        self.assertEqual(normalize_address("   "), "")


class TestExtractProperties(SimpleTestCase):
    def test_reads_the_property_level_fields(self):
        [prop] = extract_properties(_sample())
        self.assertEqual(prop["address"], "14 Union St\nSan Diego, CA 92101")
        self.assertEqual(prop["estimated_value"], 444000)
        self.assertEqual(prop["estimated_equity"], 50000)
        self.assertAlmostEqual(prop["ltv"], 0.1126)
        self.assertEqual(prop["property_type"], "Single Family")
        self.assertEqual(prop["owner_names"], "John Smith / Jane Smith")
        self.assertFalse(prop["has_hoa"])

    def test_summarises_the_loans_recorded_against_the_property(self):
        [prop] = extract_properties(_sample())
        self.assertEqual(prop["open_loan_count"], 1)
        self.assertEqual(prop["open_loan_balance"], 402199)
        self.assertAlmostEqual(prop["open_loan_payment"], 2018.63)

    def test_keeps_the_raw_object(self):
        [prop] = extract_properties(_sample())
        self.assertEqual(prop["raw_payload"]["PropertyType"], "Single Family")

    def test_several_properties_come_back_in_order(self):
        props = extract_properties(_two_property_payload())
        self.assertEqual(len(props), 2)
        self.assertEqual(props[1]["owner_names"], "Bennett Property Group LLC")
        self.assertTrue(props[1]["has_hoa"])

    def test_missing_properties_key_is_not_an_error(self):
        self.assertEqual(extract_properties({}), [])
        self.assertEqual(extract_properties({"Properties": None}), [])
        self.assertEqual(extract_properties(None), [])

    def test_property_without_an_address_is_skipped(self):
        data = _sample()
        data["Properties"][0].pop("Address")
        self.assertEqual(extract_properties(data), [])

    def test_unknown_numbers_stay_none_and_are_not_zeroed(self):
        """A zero equity and an unknown equity are different facts.

        The provenance work exists because those were conflated before, so a
        missing vendor figure must not arrive downstream as 0.
        """
        data = _sample()
        for key in ("EstimatedValue", "EstimatedEquity", "LoanToValueRatio"):
            data["Properties"][0].pop(key)
        [prop] = extract_properties(data)
        self.assertIsNone(prop["estimated_value"])
        self.assertIsNone(prop["estimated_equity"])
        self.assertIsNone(prop["ltv"])

    def test_property_with_no_loans_reports_zero_not_none(self):
        """No recorded loans IS a known quantity -- the property is owned free
        and clear. That is different from an unknown value."""
        data = _sample()
        data["Properties"][0]["OpenLoans"] = []
        [prop] = extract_properties(data)
        self.assertEqual(prop["open_loan_count"], 0)
        self.assertEqual(prop["open_loan_balance"], 0)
        self.assertEqual(prop["open_loan_payment"], 0)


class TestPersistPropertyEntries(TestCase):
    USER_ID = 313313

    def test_writes_one_row_per_property(self):
        persist_property_entries(_two_property_payload(), user_id=self.USER_ID)
        self.assertEqual(PropertyEntry.objects.filter(user_id=self.USER_ID).count(), 2)

    def test_raw_payload_is_saved_without_owner_names(self):
        """Vesting names can belong to people who are not our borrower; they
        are kept in owner_names only, never in the raw vendor object."""
        data = _sample()
        data["Properties"][0]["OpenLoans"][0]["BorrowerNames"] = "Ex Spouse"
        persist_property_entries(data, user_id=self.USER_ID)
        row = PropertyEntry.objects.get(user_id=self.USER_ID)
        self.assertEqual(row.owner_names, "John Smith / Jane Smith")
        self.assertNotIn("OwnerNames", row.raw_payload)
        self.assertNotIn("BorrowerNames", row.raw_payload["OpenLoans"][0])
        self.assertEqual(
            row.raw_payload["OpenLoans"], _sample()["Properties"][0]["OpenLoans"]
        )
        self.assertEqual(row.raw_payload["PropertyType"], "Single Family")

    def test_a_second_pull_refreshes_rather_than_duplicates(self):
        persist_property_entries(_sample(), user_id=self.USER_ID)
        data = _sample()
        data["Properties"][0]["EstimatedValue"] = 480000
        persist_property_entries(data, user_id=self.USER_ID)

        rows = PropertyEntry.objects.filter(user_id=self.USER_ID)
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.first().estimated_value, 480000)

    def test_the_same_address_spelled_differently_is_one_property(self):
        persist_property_entries(_sample(), user_id=self.USER_ID)
        data = _sample()
        data["Properties"][0]["Address"] = "  14 union st   San Diego,  CA 92101 "
        persist_property_entries(data, user_id=self.USER_ID)
        self.assertEqual(PropertyEntry.objects.filter(user_id=self.USER_ID).count(), 1)

    def test_rent_is_not_populated_by_this_slice(self):
        """Rent has no vendor source. It is rep-entered from the lease in a
        later slice, and must stay null rather than be inferred here."""
        persist_property_entries(_sample(), user_id=self.USER_ID)
        row = PropertyEntry.objects.get(user_id=self.USER_ID)
        self.assertIsNone(row.monthly_rent)
        self.assertEqual(row.rent_source, "")

    def test_the_clients_own_address_is_flagged_primary(self):
        persist_property_entries(
            _two_property_payload(),
            user_id=self.USER_ID,
            client_address="14 Union St, San Diego, CA 92101",
        )
        rows = {
            r.owner_names: r.is_primary
            for r in PropertyEntry.objects.filter(user_id=self.USER_ID)
        }
        self.assertTrue(rows["John Smith / Jane Smith"])
        self.assertFalse(rows["Bennett Property Group LLC"])

    def test_no_primary_flagged_when_nothing_matches(self):
        persist_property_entries(
            _two_property_payload(),
            user_id=self.USER_ID,
            client_address="99 Nowhere Rd, Austin, TX 78757",
        )
        self.assertFalse(
            PropertyEntry.objects.filter(user_id=self.USER_ID, is_primary=True).exists()
        )

    def test_empty_payload_writes_nothing_and_does_not_raise(self):
        persist_property_entries({}, user_id=self.USER_ID)
        self.assertEqual(PropertyEntry.objects.filter(user_id=self.USER_ID).count(), 0)

    def test_a_rep_added_property_survives_a_re_pull(self):
        """EXSTNGIMPL-299. The vendor does not know about an entity-held door
        someone typed in, so a pull that never contained it must not overwrite
        the correction the DSCR dashboard exists to let a rep make."""
        persist_property_entries(_sample(), user_id=self.USER_ID)
        row = PropertyEntry.objects.get(user_id=self.USER_ID)
        row.source = PropertyEntry.SOURCE_MANUAL
        row.estimated_value = 999000
        row.save()

        data = _sample()
        data["Properties"][0]["EstimatedValue"] = 480000
        persist_property_entries(data, user_id=self.USER_ID)

        row.refresh_from_db()
        self.assertEqual(row.estimated_value, 999000)
        self.assertEqual(row.source, PropertyEntry.SOURCE_MANUAL)

    def test_a_vendor_property_is_labelled_prefi(self):
        persist_property_entries(_sample(), user_id=self.USER_ID)
        row = PropertyEntry.objects.get(user_id=self.USER_ID)
        self.assertEqual(row.source, PropertyEntry.SOURCE_PREFI)

    def test_one_clients_properties_do_not_leak_into_another(self):
        persist_property_entries(_sample(), user_id=self.USER_ID)
        persist_property_entries(_two_property_payload(), user_id=self.USER_ID + 1)
        self.assertEqual(PropertyEntry.objects.filter(user_id=self.USER_ID).count(), 1)
        self.assertEqual(
            PropertyEntry.objects.filter(user_id=self.USER_ID + 1).count(), 2
        )


class TestComposeClientAddress(SimpleTestCase):
    """The client's address on file is FOUR columns; the vendor sends one string.

    `users.address` holds the street alone. Passing it as the primary-match key
    compared "14 UNION ST" against "14 UNION ST SAN DIEGO CA 92101", which can
    never match -- so no property of any client was ever flagged primary.
    """

    def test_the_four_columns_normalize_to_the_vendors_one_line_form(self):
        composed = compose_client_address("14 Union St", "San Diego", "CA", "92101")
        self.assertEqual(
            normalize_address(composed),
            normalize_address("14 Union St\nSan Diego, CA 92101"),
        )

    def test_a_truncated_or_numeric_zip_is_padded_to_five(self):
        """Some prod rows store the ZIP numerically, which drops a leading zero
        (see ZipCodeField). The vendor always sends five digits, so an unpadded
        02101 would miss its own house."""
        composed = compose_client_address("5 Beacon St", "Boston", "MA", 2101)
        self.assertEqual(
            normalize_address(composed),
            normalize_address("5 Beacon St\nBoston, MA 02101"),
        )

    def test_missing_parts_leave_no_dangling_separators(self):
        self.assertEqual(
            compose_client_address("14 Union St", None, "", None), "14 Union St"
        )

    def test_no_address_on_file_composes_to_empty(self):
        """Empty must stay empty: persist_property_entries flags nothing primary
        on a falsy key, and a stray separator would make it truthy."""
        self.assertEqual(compose_client_address(None, None, None, None), "")
        self.assertEqual(compose_client_address("", "", "", ""), "")


class TestSoftPullRowsAreUnchanged(SimpleTestCase):
    """The invariant that matters: this is an additive store.

    Credit-report tradelines still replace Properties[].OpenLoans[], and no
    displayed number moves. If persisting the grouping ever changes a
    soft-pull row, that is a regression regardless of how good the new store is.
    """

    def test_to_soft_pull_rows_output_is_untouched(self):
        from sales_app.utils.prefi.mapping import to_soft_pull_rows

        before = to_soft_pull_rows(_sample(), user_id=self.__class__.__name__ and 1)
        extract_properties(_sample())
        after = to_soft_pull_rows(_sample(), user_id=1)
        self.assertEqual(before, after)

    def test_extraction_does_not_mutate_the_vendor_payload(self):
        data = _two_property_payload()
        snapshot = copy.deepcopy(data)
        extract_properties(data)
        self.assertEqual(data, snapshot)


class TestStripPropertyOwnerNamesCommand(TestCase):
    """Rows written before names were stripped on save."""

    def _run(self, *args):
        from io import StringIO

        from django.core.management import call_command

        out = StringIO()
        call_command("strip_property_owner_names", *args, stdout=out)
        return out.getvalue()

    def setUp(self):
        raw = _sample()["Properties"][0]
        raw["OpenLoans"][0]["BorrowerNames"] = "Ex Spouse"
        self.row = PropertyEntry.objects.create(
            user_id=1,
            address="14 Union St",
            address_normalized="14 UNION ST",
            owner_names="John Smith / Jane Smith",
            raw_payload=raw,
        )

    def test_preview_counts_and_changes_nothing(self):
        self.assertIn("Would strip names from 1 of 1", self._run())
        self.row.refresh_from_db()
        self.assertIn("OwnerNames", self.row.raw_payload)

    def test_apply_strips_names_and_second_run_is_a_no_op(self):
        out = self._run("--apply")
        self.assertIn("Stripped names from 1 of 1", out)
        self.assertNotIn("John Smith", out)
        self.row.refresh_from_db()
        self.assertNotIn("OwnerNames", self.row.raw_payload)
        self.assertNotIn("BorrowerNames", self.row.raw_payload["OpenLoans"][0])
        self.assertEqual(
            self.row.raw_payload["OpenLoans"][0]["LenderName"], "Lender Name LLC"
        )
        self.assertEqual(self.row.owner_names, "John Smith / Jane Smith")
        self.assertIn("Stripped names from 0 of 1", self._run("--apply"))
