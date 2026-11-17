"""Shape translation for DataMoon's Enrichment API, and the two guards on it.

The properties worth locking are the ones that are dangerous to get wrong:

* a phone lookup can return a DIFFERENT PERSON at the same address, so an
  identity is only ours if the first name agrees
* only allowlisted fields are ever extracted, so a new vendor field cannot
  silently start being stored

Payload fragments below are trimmed copies of real 2026-09-28 responses.
No network.
"""

from django.test import SimpleTestCase

from sales_app.utils.datamoon import mapping

# uid 371740 in prod: DAWN WIKLE. Verified match -- name, street and zip all
# agreed with our own record.
WIKLE = {
    "firstName": "Dawn",
    "lastName": "Wikle",
    "address": "106 Sherry Ln",
    "city": "Nashville",
    "zip": "31639",
    "data": {
        "homeValue": 281200,
        "homeOwnership": "Home Owner",
        "creditRange": "D. 650-699",
        "creditMidpoints": 675,
        "householdIncomeMidpoint": 125000,
        "householdNetWorthMidpoint": 37500,
        "lengthOfResidence": 15,
        "dwellingType": "Single Family",
        "veteranHh": 0,
        # Everything below is deliberately NOT extracted. See ALLOWED_DATA_FIELDS.
        "gender": "Female",
        "maritalStatus": "Single",
        "age": 63,
        "birthYear": 1963,
        "education": "Completed Graduate School",
        "generation": "2. Generation X (1961-1981)",
        "numChildrenHh": 1,
        "childrenHh": 1,
        "occupationDetail": "Administration/Management",
        "urbanicity": "1. Rural",
    },
    "phones": [
        {"phone": "2298544348", "dnc": 1, "type": "Mobile", "carrier": "Verizon"},
        {"phone": "2298552211", "dnc": 0, "type": "LandLine", "carrier": "AT&T"},
    ],
}

# uid 371797 in prod is VICTORIA Lawson. DataMoon returned RONALD Lawson --
# same surname, same street, different person. This is the real 2026-09-28
# result, not a hypothetical.
LAWSON_SPOUSE = {
    "firstName": "Ronald",
    "lastName": "Lawson",
    "address": "9110 Cambon St",
    "city": "Spring Valley",
    "zip": "91977",
    "data": {"homeValue": 725800, "creditMidpoints": 775, "veteranHh": 1},
    "phones": [],
}


def payload(*identities):
    return {"success": True, "customId": None, "data": {"identities": list(identities)}}


class IdentityMatchTests(SimpleTestCase):
    def test_identity_is_returned_when_the_first_name_agrees(self):
        self.assertEqual(
            mapping.match_identity(payload(WIKLE), "DAWN")["lastName"], "Wikle"
        )

    def test_a_different_first_name_at_the_same_address_is_not_our_client(self):
        """The Lawson case. Matching on the phone alone would attribute a
        spouse's credit, income and veteran status to the client."""
        self.assertIsNone(mapping.match_identity(payload(LAWSON_SPOUSE), "Victoria"))

    def test_no_identities_is_not_a_match(self):
        self.assertIsNone(mapping.match_identity(payload(), "Dawn"))

    def test_a_client_with_no_first_name_on_file_is_never_matched(self):
        """8,397 clients have gaps in their record. Treating a missing first
        name as 'matches anything' would attribute strangers' data to them."""
        self.assertIsNone(mapping.match_identity(payload(WIKLE), None))
        self.assertIsNone(mapping.match_identity(payload(WIKLE), ""))

    def test_the_right_identity_is_picked_out_of_several(self):
        self.assertEqual(
            mapping.match_identity(payload(LAWSON_SPOUSE, WIKLE), "dawn")["firstName"],
            "Dawn",
        )

    def test_a_non_dict_entry_in_identities_is_skipped(self):
        """The vendor payload is untrusted input; a stray null in the array
        must not take the whole lookup down with an AttributeError."""
        malformed = {"data": {"identities": [None, WIKLE]}}
        self.assertEqual(mapping.match_identity(malformed, "Dawn")["lastName"], "Wikle")


class AllowlistTests(SimpleTestCase):
    """An allowlist, not a blocklist: a field DataMoon adds next month must not
    start being stored merely because nobody thought to ban it."""

    def test_useful_fields_are_extracted(self):
        fields = mapping.enrichment_fields(WIKLE)
        self.assertEqual(fields["homeValue"], 281200)
        self.assertEqual(fields["veteranHh"], 0)
        self.assertEqual(fields["lengthOfResidence"], 15)

    def test_ecoa_sensitive_fields_are_never_extracted(self):
        """ECOA/Reg B prohibits sex, marital status and age as a basis; the
        rest are close proxies. Same reasoning as elementix._BLOCKED_PARAMS,
        enforced here because this is the only door into our database."""
        fields = mapping.enrichment_fields(WIKLE)
        for banned in (
            "gender",
            "maritalStatus",
            "age",
            "birthYear",
            "education",
            "generation",
            "numChildrenHh",
            "childrenHh",
        ):
            self.assertNotIn(banned, fields)

    def test_an_unknown_new_vendor_field_is_dropped(self):
        identity = {"data": dict(WIKLE["data"], someNewField="surprise")}
        self.assertNotIn("someNewField", mapping.enrichment_fields(identity))

    def test_the_allowlist_is_not_silently_emptied(self):
        self.assertIn("veteranHh", mapping.ALLOWED_DATA_FIELDS)
        self.assertIn("homeValue", mapping.ALLOWED_DATA_FIELDS)

    def test_credit_is_kept_under_its_own_name(self):
        """Measured against our stored FICO this estimate was wrong by 88
        points on one of five clients. It must never land in users.fico, so it
        is not called 'fico' anywhere on the way in."""
        fields = mapping.enrichment_fields(WIKLE)
        self.assertEqual(fields["creditMidpoints"], 675)
        self.assertNotIn("fico", fields)


class DncTests(SimpleTestCase):
    def test_only_flagged_numbers_are_returned(self):
        self.assertEqual(mapping.dnc_numbers(WIKLE), ["2298544348"])

    def test_an_identity_with_no_phones_yields_nothing(self):
        self.assertEqual(mapping.dnc_numbers(LAWSON_SPOUSE), [])

    def test_a_non_dict_entry_in_phones_does_not_raise(self):
        """Same hard boundary as _identities, and it matters more here.

        dnc_numbers runs BEFORE the snapshot write, so an AttributeError on a
        stray null aborts the request and throws away a vendor answer we have
        already been billed for -- it never reaches the write's try/except.
        """
        malformed = {
            "phones": [None, "2298544348", {"phone": "2298544348", "dnc": True}]
        }
        self.assertEqual(mapping.dnc_numbers(malformed), ["2298544348"])


class ClassifyTests(SimpleTestCase):
    """Three outcomes, because 'we found nothing' is not 'we refused it'."""

    def test_no_identities_is_no_match(self):
        outcome, identity, vendor_first = mapping.classify(
            {"data": {"identities": []}}, "DAWN"
        )
        self.assertEqual(outcome, mapping.NO_MATCH)
        self.assertIsNone(identity)
        self.assertEqual(vendor_first, "")

    def test_a_matching_first_name_is_matched(self):
        payload = {"data": {"identities": [{"firstName": "Dawn", "data": {}}]}}
        outcome, identity, vendor_first = mapping.classify(payload, "DAWN")
        self.assertEqual(outcome, mapping.MATCHED)
        self.assertIsNotNone(identity)
        self.assertEqual(vendor_first, "Dawn")

    def test_a_different_person_at_the_address_is_rejected_not_absent(self):
        """The Lawson case. The vendor DID return a household."""
        payload = {"data": {"identities": [{"firstName": "Ronald", "data": {}}]}}
        outcome, identity, vendor_first = mapping.classify(payload, "VICTORIA")
        self.assertEqual(outcome, mapping.IDENTITY_REJECTED)
        self.assertIsNone(identity)
        self.assertEqual(vendor_first, "Ronald")

    def test_a_client_with_no_first_name_is_rejected_not_absent(self):
        payload = {"data": {"identities": [{"firstName": "Ronald", "data": {}}]}}
        outcome, identity, vendor_first = mapping.classify(payload, "")
        self.assertEqual(outcome, mapping.IDENTITY_REJECTED)
        self.assertIsNone(identity)
        self.assertEqual(vendor_first, "Ronald")

    def test_the_matched_identity_is_returned_not_just_the_first(self):
        """A regression returning identities[0] on a match would go
        undetected if the match were always first in the payload."""
        payload = {
            "data": {
                "identities": [
                    {"firstName": "Ronald", "data": {}},
                    {"firstName": "Dawn", "data": {"homeValue": 1}},
                ]
            }
        }
        outcome, identity, vendor_first = mapping.classify(payload, "dawn")
        self.assertEqual(outcome, mapping.MATCHED)
        self.assertEqual(identity["firstName"], "Dawn")
        self.assertEqual(vendor_first, "Dawn")

    def test_a_non_dict_entry_in_identities_does_not_raise(self):
        payload = {"data": {"identities": [None, {"firstName": "Dawn", "data": {}}]}}
        outcome, identity, vendor_first = mapping.classify(payload, "DAWN")
        self.assertEqual(outcome, mapping.MATCHED)
        self.assertIsNotNone(identity)
        self.assertEqual(vendor_first, "Dawn")
