"""Turning one PropertyDetail payload into stored columns.

IMPORTANT -- THE FIXTURE IS SYNTHETIC, NOT RECORDED.

REAL_ESTATE_API_KEY was unavailable when this was written, so no real vendor
response has ever been captured. property_detail_synthetic.json is invented
from what prior work believed the shape to be. It exercises the parsing
MACHINERY -- dotted-path reading, outcome classification, coercion, the name
gate -- all of which are independent of the vendor's exact field names.

What it does NOT prove is that DEED_PATHS points at anything real. Those paths
are unverified. Confirm them against a recorded payload before trusting any
coverage number this module produces: a wrong path yields None, which reports
as "the vendor has no data" and is indistinguishable from genuine poor
coverage.

SimpleTestCase: pure JSON-in/dict-out, no models, no database.
"""

import json
from decimal import Decimal
from pathlib import Path

from django.test import SimpleTestCase

from sales_app.completeness.deed import (
    DEED_PATHS,
    HELOC_PATHS,
    OWNER_NAME_PATHS,
    Outcome,
    classify_outcome,
    extract_deed,
    name_matches,
    read_path,
    select_first_mortgage,
    select_heloc,
)

FIXTURES = Path(__file__).parent / "fixtures"
SYNTHETIC = json.loads(
    (FIXTURES / "property_detail_synthetic.json").read_text(encoding="utf-8")
)
NOT_FOUND = json.loads(
    (FIXTURES / "property_detail_not_found.json").read_text(encoding="utf-8")
)

# Recorded 2026-08-18 from the live PropertyDetail endpoint, then scrubbed:
# every real name, address and record number replaced with an invented one,
# structure and field names left exactly as the vendor returned them.
HIT = json.loads((FIXTURES / "property_detail_hit.json").read_text(encoding="utf-8"))
HELOC = json.loads(
    (FIXTURES / "property_detail_heloc.json").read_text(encoding="utf-8")
)
NO_MORTGAGE = json.loads(
    (FIXTURES / "property_detail_no_mortgage.json").read_text(encoding="utf-8")
)


class ReadPathTests(SimpleTestCase):
    """Path reading is vendor-independent -- these assertions are trustworthy."""

    def test_reads_a_nested_key(self):
        self.assertEqual(read_path({"a": {"b": 1}}, "a.b"), 1)

    def test_reads_a_list_index(self):
        self.assertEqual(read_path({"a": [{"b": 2}]}, "a.0.b"), 2)

    def test_missing_key_returns_none(self):
        self.assertIsNone(read_path({"a": {}}, "a.b"))

    def test_index_past_the_end_returns_none(self):
        self.assertIsNone(read_path({"a": []}, "a.0.b"))

    def test_none_payload_returns_none(self):
        self.assertIsNone(read_path(None, "a.b"))

    def test_a_scalar_midway_returns_none(self):
        self.assertIsNone(read_path({"a": 5}, "a.b"))

    def test_an_index_into_a_dict_returns_none(self):
        self.assertIsNone(read_path({"a": {"0": 1}}, "a.0"))


class ClassifyOutcomeTests(SimpleTestCase):
    def test_a_payload_with_a_mortgage_is_a_hit(self):
        self.assertEqual(classify_outcome(SYNTHETIC), Outcome.HIT)

    def test_a_404_body_is_not_found(self):
        self.assertEqual(classify_outcome(NOT_FOUND), Outcome.NOT_FOUND)

    def test_the_error_marker_from_the_client_is_not_found(self):
        """fetch_property_detail_api returns this exact shape on a 404."""
        self.assertEqual(
            classify_outcome({"_error": "not_found", "statusCode": 404}),
            Outcome.NOT_FOUND,
        )

    def test_a_property_with_no_current_mortgage_is_no_mortgage(self):
        self.assertEqual(
            classify_outcome({"data": {"currentMortgages": []}}), Outcome.NO_MORTGAGE
        )

    def test_none_is_an_error(self):
        self.assertEqual(classify_outcome(None), Outcome.ERROR)

    def test_a_non_dict_is_an_error(self):
        self.assertEqual(classify_outcome("boom"), Outcome.ERROR)


class ExtractDeedTests(SimpleTestCase):
    def test_returns_every_declared_column_even_when_absent(self):
        """A caller must not be able to confuse a typo'd path with a null value."""
        extracted = extract_deed({"data": {"currentMortgages": [{}]}})
        self.assertEqual(set(extracted), set(DEED_PATHS) | set(HELOC_PATHS))
        self.assertTrue(all(v is None for v in extracted.values()))

    def test_a_not_found_payload_extracts_nothing(self):
        extracted = extract_deed(NOT_FOUND)
        self.assertTrue(all(value is None for value in extracted.values()))

    def test_coerces_against_the_synthetic_shape(self):
        """Exercises coercion. Does NOT prove the paths match the real vendor."""
        extracted = extract_deed(SYNTHETIC)
        self.assertEqual(extracted["lender_name"], "EXAMPLE MORTGAGE CO")
        self.assertEqual(extracted["term_months"], 360)

    def test_a_blank_string_becomes_none(self):
        payload = {"data": {"currentMortgages": [{"lenderName": "   "}]}}
        self.assertIsNone(extract_deed(payload)["lender_name"])

    def test_an_unparseable_number_becomes_none_rather_than_raising(self):
        payload = {"data": {"currentMortgages": [{"interestRate": "not a number"}]}}
        self.assertIsNone(extract_deed(payload)["interest_rate"])


class NameMatchTests(SimpleTestCase):
    """The gate that stops one household's deed appearing on another's profile."""

    def match(self, owner, first, last):
        return name_matches(
            {"data": {"ownerInfo": {"owner1FullName": owner}}}, first, last
        )

    def test_exact_owner_name_matches(self):
        self.assertTrue(self.match("JOHN KRAKOV", "JOHN", "KRAKOV"))

    def test_middle_initial_still_matches(self):
        self.assertTrue(self.match("JOHN D KRAKOV", "JOHN", "KRAKOV"))

    def test_case_and_spacing_are_ignored(self):
        self.assertTrue(self.match("  john   krakov ", "John", "Krakov"))

    def test_a_comma_separated_owner_matches(self):
        self.assertTrue(self.match("KRAKOV, JOHN", "JOHN", "KRAKOV"))

    def test_a_different_family_does_not_match(self):
        self.assertFalse(self.match("SARAH MILLER", "JOHN", "KRAKOV"))

    def test_same_last_name_different_first_does_not_match(self):
        """Fails closed: a relative at the same address is not this client."""
        self.assertFalse(self.match("SARAH KRAKOV", "JOHN", "KRAKOV"))

    def test_a_compound_surname_matches_however_it_is_split(self):
        self.assertTrue(self.match("Cortenia Just Bourgeois", "CORTENIA", "JUSTBOURGEOIS"))
        self.assertTrue(self.match("CORTENIA JUSTBOURGEOIS", "Cortenia", "Just Bourgeois"))
        self.assertTrue(self.match("MARIA SMITH-JONES", "MARIA", "SMITH JONES"))

    def test_a_surname_inside_another_word_does_not_match(self):
        self.assertFalse(self.match("JOHN GOLDSMITH", "JOHN", "SMITH"))

    def test_a_partial_compound_surname_does_not_match(self):
        self.assertFalse(self.match("CORTENIA JUST", "CORTENIA", "JUSTBOURGEOIS"))

    def test_no_owner_block_does_not_match(self):
        self.assertFalse(name_matches({"data": {}}, "JOHN", "KRAKOV"))

    def test_missing_client_name_does_not_match(self):
        self.assertFalse(self.match("JOHN KRAKOV", None, None))

    def test_blank_client_name_does_not_match(self):
        self.assertFalse(self.match("JOHN KRAKOV", "", ""))

    def test_none_payload_does_not_match(self):
        self.assertFalse(name_matches(None, "JOHN", "KRAKOV"))


class RecordedPathTests(SimpleTestCase):
    def test_deed_paths_are_marked_recorded(self):
        """Replaces the UNVERIFIED tripwire, on the terms it set.

        It said to delete it only together with a recorded payload and a test
        that resolves every path against it. Both arrived 2026-08-18:
        RecordedPayloadTests below walks each path through a real response.
        This now guards the opposite mistake -- adding a fresh guess to
        DEED_PATHS without recording a payload that proves it.
        """
        from sales_app.completeness import deed

        self.assertIn("VERIFIED 2026-08-18", deed.__doc__)
        self.assertNotIn("GUESS", deed.__doc__)


class RecordedPayloadTests(SimpleTestCase):
    """Every path in this module, resolved against a RECORDED vendor payload.

    These are the tests the UNVERIFIED tripwire asked for. The fixtures are
    real PropertyDetail responses with names, addresses and record numbers
    replaced by invented ones -- the structure and field names are the
    vendor's own, so a path that resolves here resolves in production.
    """

    def test_every_deed_path_exists_in_the_recorded_payload(self):
        """A path that resolves to nothing is a WRONG path, not an empty vendor.

        read_path() returns None for both, so this walks the payload itself
        and asserts the final key is present -- interest_rate is the case
        that matters: the key is there and the vendor's value is null.
        """
        data = HIT["data"]
        for column, path in DEED_PATHS.items():
            node, segments = data, path.split(".")
            for segment in segments[:-1]:
                node = node[int(segment)] if segment.isdigit() else node[segment]
            self.assertIn(
                segments[-1],
                node,
                f"{column}: DEED_PATHS points at {path!r}, which the vendor "
                f"does not return",
            )

    def test_every_owner_name_path_exists_in_the_recorded_payload(self):
        data = HIT["data"]
        for path in OWNER_NAME_PATHS:
            node, segments = data, path.split(".")
            for segment in segments[:-1]:
                node = node[int(segment)] if segment.isdigit() else node[segment]
            self.assertIn(
                segments[-1],
                node,
                f"OWNER_NAME_PATHS points at {path!r}, which the vendor "
                f"does not return",
            )

    def test_the_recorded_hit_extracts_the_values_on_the_deed(self):
        extracted = extract_deed(HIT)
        self.assertEqual(extracted["loan_amount"], Decimal("429000"))
        self.assertEqual(extracted["term_months"], 360)
        self.assertEqual(extracted["loan_type"], "Va")
        self.assertEqual(extracted["estimated_value"], Decimal("699000"))
        self.assertEqual(extracted["recording_date"], "2025-11-25T00:00:00.000Z")
        self.assertEqual(extracted["maturity_date"], "2056-01-01T00:00:00.000Z")
        self.assertTrue(extracted["lender_name"])

    def test_the_vendor_leaves_the_interest_rate_null_on_a_real_deed(self):
        """Not a parsing failure: the path is right and the value is absent.

        True of all three payloads recorded here, and NOT true in general --
        the 300-client probe measured interestRate populated on 46.0% of
        properties. Kept as a reminder that a null here is the vendor's
        silence, not a broken path; do not re-derive a coverage rate from
        these fixtures.
        """
        self.assertIsNone(extract_deed(HIT)["interest_rate"])
        self.assertIsNone(extract_deed(HELOC)["interest_rate"])
        self.assertIn("interestRate", HIT["data"]["currentMortgages"][0])

    def test_the_recorded_outcomes_classify_correctly(self):
        self.assertEqual(classify_outcome(HIT), Outcome.HIT)
        self.assertEqual(classify_outcome(HELOC), Outcome.HIT)
        self.assertEqual(classify_outcome(NO_MORTGAGE), Outcome.NO_MORTGAGE)
        self.assertEqual(classify_outcome(NOT_FOUND), Outcome.NOT_FOUND)

    def test_a_heloc_can_occupy_the_first_position(self):
        """currentMortgages[0] is not necessarily the first mortgage.

        This one is a revolving credit line reported as position "First".
        Anything presenting DEED_PATHS values as the client's mortgage has to
        check loanType, or it will show a HELOC lender as their servicer.
        """
        first = HELOC["data"]["currentMortgages"][0]
        self.assertEqual(first["position"], "First")
        self.assertEqual(first["loanType"], "Credit Line (Revolving) / Heloc")
        # and so it is NOT surfaced as the client's mortgage
        self.assertIsNone(extract_deed(HELOC)["loan_type"])


class JointOwnerTests(SimpleTestCase):
    """The client is not always owner 1.

    Both recorded hits carry a populated owner2FullName. Reading only the
    first non-empty candidate would fail closed on every household where the
    client is the second name on the deed -- correct but needlessly blind.
    """

    def payload(self, **owner_info):
        return {"data": {"ownerInfo": owner_info}}

    def test_the_client_as_owner_two_matches(self):
        self.assertTrue(
            name_matches(
                self.payload(
                    owner1FullName="SARAH MILLER", owner2FullName="JOHN KRAKOV"
                ),
                "JOHN",
                "KRAKOV",
            )
        )

    def test_the_client_as_owner_one_still_matches(self):
        self.assertTrue(
            name_matches(
                self.payload(
                    owner1FullName="JOHN KRAKOV", owner2FullName="SARAH MILLER"
                ),
                "JOHN",
                "KRAKOV",
            )
        )

    def test_neither_owner_matching_still_fails_closed(self):
        self.assertFalse(
            name_matches(
                self.payload(
                    owner1FullName="SARAH MILLER", owner2FullName="DAVID MILLER"
                ),
                "JOHN",
                "KRAKOV",
            )
        )

    def test_the_grantee_on_the_mortgage_is_a_candidate(self):
        """lastSale.grantee did not exist; granteeName on the mortgage does."""
        self.assertTrue(
            name_matches(
                {"data": {"currentMortgages": [{"granteeName": "JOHN KRAKOV"}]}},
                "JOHN",
                "KRAKOV",
            )
        )


class MortgageSelectionTests(SimpleTestCase):
    """Which entry in currentMortgages is the client's mortgage.

    Taking [0] was safe only as long as nobody had looked. One recorded
    property's [0] is a revolving credit line at position "First".
    """

    def entries(self, *types):
        return {
            "data": {
                "currentMortgages": [
                    {
                        "loanTypeCode": code,
                        "loanType": label,
                        "lenderName": f"{label} BANK",
                        "amount": amount,
                    }
                    for code, label, amount in types
                ]
            }
        }

    def test_a_credit_line_is_not_the_first_mortgage(self):
        payload = self.entries(
            ("LOC", "Credit Line (Revolving) / Heloc", 69000),
            ("CNV", "Conventional", 400000),
        )
        first = select_first_mortgage(payload)
        self.assertEqual(first["loanType"], "Conventional")

    def test_the_credit_line_is_found_separately(self):
        payload = self.entries(
            ("LOC", "Credit Line (Revolving) / Heloc", 69000),
            ("CNV", "Conventional", 400000),
        )
        self.assertEqual(select_heloc(payload)["amount"], 69000)

    def test_a_property_whose_only_lien_is_a_credit_line_has_no_first_mortgage(self):
        self.assertIsNone(select_first_mortgage(HELOC))
        self.assertIsNotNone(select_heloc(HELOC))

    def test_a_property_with_no_credit_line_has_no_heloc(self):
        self.assertIsNone(select_heloc(HIT))
        self.assertIsNotNone(select_first_mortgage(HIT))

    def test_the_label_identifies_a_credit_line_when_the_code_does_not(self):
        """loanTypeCode is one observation, not a documented vocabulary."""
        payload = {
            "data": {
                "currentMortgages": [
                    {"loanTypeCode": "", "loanType": "Credit Line (Revolving) / Heloc"}
                ]
            }
        }
        self.assertIsNotNone(select_heloc(payload))
        self.assertIsNone(select_first_mortgage(payload))

    def test_no_mortgages_selects_nothing(self):
        self.assertIsNone(select_first_mortgage(NO_MORTGAGE))
        self.assertIsNone(select_heloc(NO_MORTGAGE))
        self.assertIsNone(select_first_mortgage(None))
        self.assertIsNone(select_heloc(None))


class NewDeedColumnTests(SimpleTestCase):
    """document_date and the HELOC line, both added after the recording."""

    def test_the_document_date_is_the_origination(self):
        extracted = extract_deed(HIT)
        self.assertEqual(extracted["document_date"], "2025-11-25T00:00:00.000Z")

    def test_signing_and_recording_are_different_dates(self):
        """A week apart on the recorded HELOC, identical on the recorded hit.

        document_date is the one that answers "when did this loan start",
        which is what FinancialStatus.original_loan_date holds.
        """
        entry = select_heloc(HELOC)
        self.assertEqual(entry["documentDate"], "2026-01-23T00:00:00.000Z")
        self.assertEqual(entry["recordingDate"], "2026-01-30T00:00:00.000Z")

    def test_the_heloc_line_is_extracted_from_the_credit_line_entry(self):
        extracted = extract_deed(HELOC)
        self.assertEqual(extracted["heloc_amount"], Decimal("69000"))
        self.assertTrue(extracted["heloc_lender_name"])

    def test_the_heloc_line_is_not_the_drawn_balance(self):
        """The deed reports the line set at origination.

        FinancialStatus.heloc_balance is what the client currently owes. The
        two are different facts, so this column must never be used to fill
        the debts.heloc gap -- see registry.py, where debts.heloc has no
        deed_path on purpose.
        """
        from sales_app.completeness.registry import FIELDS

        heloc_field = next(f for f in FIELDS if f.key == "debts.heloc")
        self.assertIsNone(heloc_field.deed_path)

    def test_a_first_mortgage_property_has_no_heloc_columns(self):
        extracted = extract_deed(HIT)
        self.assertIsNone(extracted["heloc_amount"])
        self.assertIsNone(extracted["heloc_lender_name"])

    def test_a_heloc_only_property_fills_no_first_mortgage_columns(self):
        """Its lender is not their servicer, so the lender fallback must skip it."""
        extracted = extract_deed(HELOC)
        self.assertIsNone(extracted["lender_name"])
        self.assertIsNone(extracted["loan_amount"])
        self.assertIsNone(extracted["term_months"])


class ExtractedColumnsMatchTheModelTests(SimpleTestCase):
    def test_every_extracted_key_is_a_property_record_field(self):
        """fetch_property_data splats **extract_deed() into update_or_create.

        A key with no matching column raises FieldError mid-backfill, after
        the vendor call has already been paid for. This is the test that
        stops a new DEED_PATHS entry from shipping without its migration.
        """
        from sales_app.models import PropertyRecord

        columns = {field.name for field in PropertyRecord._meta.get_fields()}
        extracted = set(DEED_PATHS) | set(HELOC_PATHS)
        self.assertEqual(extracted - columns, set())
