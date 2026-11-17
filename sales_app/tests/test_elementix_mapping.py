"""Tests for normalizing Elementix payloads into what our views and scoring
consume.

TestNormalizeResponses below covers the QUARANTINED CSV-handoff trial path in
mapping.py. That vendor schema is UNVERIFIED -- there is no public API
documentation and no sandbox for it, so the shape encoded there is inferred
from product pages and must be corrected against a real payload before that
path is ever trusted again. Those tests pin the two things that stay true
regardless of schema: absent data must degrade to "no match" rather than
raise, and results must key back to OUR user_id.

SearchResultTests below covers the live POST /search endpoint and is shaped
from a real 200 response -- see the docstring on that class.
"""

from django.test import SimpleTestCase

from sales_app.utils.elementix import mapping
from sales_app.utils.elementix.mapping import normalize_responses

REF_MAP = {"ELX-AAAA": 225093, "ELX-BBBB": 219216}

PAYLOAD = {
    "results": [
        {
            "ref": "ELX-AAAA",
            "match": {"found": True},
            "entities": [{"name": "Cole Holdings LLC"}, {"name": "Cole Rentals LP"}],
            "contact": {
                "emails": ["andrew@example.com"],
                "phones": ["(215) 555-1234"],
            },
        }
    ]
}


class TestNormalizeResponses(SimpleTestCase):
    def test_result_is_keyed_by_our_user_id_not_the_vendor_ref(self):
        result = normalize_responses(PAYLOAD, REF_MAP)

        self.assertIn(225093, result)
        self.assertNotIn("ELX-AAAA", result)

    def test_entities_and_contacts_are_flattened_for_scoring(self):
        result = normalize_responses(PAYLOAD, REF_MAP)[225093]

        self.assertTrue(result["matched"])
        self.assertEqual(result["entities"], ["Cole Holdings LLC", "Cole Rentals LP"])
        self.assertEqual(result["emails"], ["andrew@example.com"])
        self.assertEqual(result["phones"], ["(215) 555-1234"])

    def test_missing_sections_degrade_to_empty_rather_than_raising(self):
        payload = {"results": [{"ref": "ELX-AAAA", "match": {"found": True}}]}

        result = normalize_responses(payload, REF_MAP)[225093]

        self.assertEqual(result["entities"], [])
        self.assertEqual(result["emails"], [])
        self.assertEqual(result["phones"], [])

    def test_unfound_record_is_scored_as_a_miss(self):
        payload = {"results": [{"ref": "ELX-AAAA", "match": {"found": False}}]}

        result = normalize_responses(payload, REF_MAP)[225093]

        self.assertFalse(result["matched"])

    def test_ref_we_did_not_submit_is_ignored(self):
        payload = {"results": [{"ref": "ELX-ZZZZ", "match": {"found": True}}]}

        result = normalize_responses(payload, REF_MAP)

        self.assertEqual(result, {})

    def test_empty_payload_yields_no_matches(self):
        self.assertEqual(normalize_responses({}, REF_MAP), {})


class SearchResultTests(SimpleTestCase):
    """Shaped from the live 200 for "George Kartozia" on 2026-08-18."""

    GEORGE = {
        "id": "288bc70d-99a2-5634-a21e-5bb0fd136fbd",
        "name": "GEORGE KARTOZIA",
        "entityType": "person",
        "highlightedName": "<mark>GEORGE KARTOZIA</mark>",
        "ownershipCount": 10,
        "personCurrentExposure": 2000125,
        "mortgageCount": 16,
        "deedCount": 5,
        "state": "MD",
    }

    def test_reads_the_confirmed_field_names(self):
        row = mapping.normalize_search_result(self.GEORGE)
        self.assertEqual(row["id"], "288bc70d-99a2-5634-a21e-5bb0fd136fbd")
        self.assertEqual(row["name"], "GEORGE KARTOZIA")
        self.assertEqual(row["state"], "MD")
        self.assertEqual(row["current_exposure"], 2000125)
        self.assertEqual(row["mortgage_count"], 16)
        self.assertEqual(row["ownership_count"], 10)
        self.assertEqual(row["deed_count"], 5)

    def test_vendor_markup_never_survives_into_the_page(self):
        row = mapping.normalize_search_result(self.GEORGE)
        for value in row.values():
            self.assertNotIn("<mark>", str(value))

    def test_companies_and_addresses_are_dropped_and_counted(self):
        rows = [
            self.GEORGE,
            dict(self.GEORGE, id="c1", entityType="company"),
            dict(self.GEORGE, id="a1", entityType="address"),
        ]
        people, hidden = mapping.normalize_search_results(rows)
        self.assertEqual([p["id"] for p in people], [self.GEORGE["id"]])
        self.assertEqual(hidden, 2)

    def test_entity_type_is_matched_case_insensitively(self):
        rows = [dict(self.GEORGE, entityType="Person")]
        people, hidden = mapping.normalize_search_results(rows)
        self.assertEqual([p["id"] for p in people], [self.GEORGE["id"]])
        self.assertEqual(hidden, 0)

    def test_a_non_string_entity_type_is_never_read_as_a_person(self):
        """The str() coercion has to fail closed. A row we cannot classify is
        not a person: linking one as a person 404s the rep."""
        rows = [
            dict(self.GEORGE, entityType=v)
            for v in (5, ["person"], {"a": "person"}, None)
        ]
        people, hidden = mapping.normalize_search_results(rows)
        self.assertEqual(people, [])
        self.assertEqual(hidden, 4)

    def test_no_rows_yields_no_people_and_no_hidden(self):
        people, hidden = mapping.normalize_search_results(None)
        self.assertEqual(people, [])
        self.assertEqual(hidden, 0)

    def test_a_non_dict_row_is_counted_as_hidden_not_skipped(self):
        rows = [self.GEORGE, "not-a-row", None]
        people, hidden = mapping.normalize_search_results(rows)
        self.assertEqual([p["id"] for p in people], [self.GEORGE["id"]])
        self.assertEqual(hidden, 2)
        self.assertEqual(len(people) + hidden, len(rows))

    def test_exposure_arriving_as_a_string_is_coerced(self):
        row = mapping.normalize_search_result(
            dict(self.GEORGE, personCurrentExposure="2000125.00")
        )
        self.assertEqual(row["current_exposure"], 2000125.0)

    def test_a_row_missing_every_optional_key_does_not_raise(self):
        row = mapping.normalize_search_result({"id": "x", "entityType": "person"})
        self.assertEqual(row["name"], "(unnamed)")
        # None, not 0 -- a fabricated $0 exposure reads as "no debt
        # outstanding" rather than "Elementix didn't return this".
        self.assertIsNone(row["current_exposure"])


class LenderGraduationTests(SimpleTestCase):
    def test_institutional_from_the_start(self):
        """George's real shape: mortgage banker since 2023-12, never private."""
        out = mapping.lender_graduation(
            {"firstPrivateMoneyDate": None, "firstMortgageBankerDate": "2023-12-14"}
        )
        self.assertEqual(out["status"], "institutional_from_start")
        self.assertEqual(out["first_institutional_date"], "2023-12-14")
        self.assertIsNone(out["first_private_money_date"])

    def test_graduated_when_private_came_first(self):
        out = mapping.lender_graduation(
            {"firstPrivateMoneyDate": "2019-04-02", "firstBankDate": "2022-06-01"}
        )
        self.assertEqual(out["status"], "graduated")

    def test_private_money_only(self):
        out = mapping.lender_graduation({"firstPrivateMoneyDate": "2019-04-02"})
        self.assertEqual(out["status"], "private_only")

    def test_no_history_at_all(self):
        out = mapping.lender_graduation({})
        self.assertEqual(out["status"], "no_history")

    def test_earliest_institutional_date_wins(self):
        out = mapping.lender_graduation(
            {
                "firstBankDate": "2024-01-01",
                "firstMortgageBankerDate": "2023-12-14",
                "firstDebtFundDate": "2025-05-05",
            }
        )
        self.assertEqual(out["first_institutional_date"], "2023-12-14")

    def test_equal_dates_do_not_claim_graduation(self):
        """A deliberate policy call, and the only test that pins it.

        "Graduated" asserts movement -- institutional debt taken *after* private
        money. Two identical dates do not support that claim and are far more
        likely a same-day recording artifact, so the label declines to make it.
        Without this test a refactor could silently flip the wording on a
        borrower's profile and nothing would notice.
        """
        out = mapping.lender_graduation(
            {"firstPrivateMoneyDate": "2020-01-01", "firstBankDate": "2020-01-01"}
        )
        self.assertEqual(out["status"], "institutional_from_start")

    def test_a_malformed_person_does_not_raise(self):
        """One wrong constant must cost a panel, not the page."""
        for bad in (None, "not-a-dict", 42, []):
            self.assertEqual(
                mapping.lender_graduation(bad)["status"], "no_history"
            )

    def test_dates_that_are_not_usable_strings_count_as_absent(self):
        """An empty string and a bare int are not dates. Treating either as
        present would invent a graduation the record does not show."""
        out = mapping.lender_graduation(
            {"firstPrivateMoneyDate": "", "firstBankDate": 20230101}
        )
        self.assertEqual(out["status"], "no_history")
        self.assertIsNone(out["first_institutional_date"])

    def test_every_status_carries_a_non_empty_label(self):
        """The template reads graduation.label, never graduation.status ==
        "...", so a typo'd status string cannot silently fail to match. A
        status this function can emit but has no label for must raise here,
        in Python, rather than render blank on a rep's screen."""
        cases = [
            {"firstPrivateMoneyDate": "2019-04-02", "firstBankDate": "2022-06-01"},
            {"firstPrivateMoneyDate": None, "firstMortgageBankerDate": "2023-12-14"},
            {"firstPrivateMoneyDate": "2019-04-02"},
            {},
        ]
        for person in cases:
            out = mapping.lender_graduation(person)
            self.assertTrue(out["label"])
            self.assertIn(out["status"], mapping._GRADUATION_LABELS)


class PrivateMoneyShareTests(SimpleTestCase):
    def test_share_of_the_last_three_recorded_loans(self):
        loans = [
            {"date": "2026-02-02", "lender_type": "Private Money"},
            {"date": "2025-11-12", "lender_type": "Mortgage Banker"},
            {"date": "2025-11-07", "lender_type": "Mortgage Banker"},
            {"date": "2024-01-01", "lender_type": "Private Money"},
        ]
        self.assertEqual(mapping.private_money_share(loans), 1 / 3)

    def test_fewer_than_three_loans_yields_none_not_zero(self):
        """A 0% that means 'we don't know' reads as 'no private money'."""
        loans = [{"date": "2026-02-02", "lender_type": "Private Money"}]
        self.assertIsNone(mapping.private_money_share(loans))

    def test_no_loans_yields_none(self):
        self.assertIsNone(mapping.private_money_share([]))


class PersonOwnershipCountTests(SimpleTestCase):
    """The stat row shows current ownerships; normalize_person never read it."""

    def test_ownership_counts_come_off_the_detail_object(self):
        person = mapping.normalize_person(
            {"id": "x", "ownershipCount": 10, "ownershipRecordCount": 13}
        )
        self.assertEqual(person["ownership_count"], 10)
        self.assertEqual(person["ownership_record_count"], 13)

    def test_absent_counts_are_zero_not_missing(self):
        person = mapping.normalize_person({"id": "x"})
        self.assertEqual(person["ownership_count"], 0)

    def test_normalize_person_carries_the_graduation(self):
        """The template reads person.graduation.status; no raw vendor dict
        may reach a view for this. George's real shape: mortgage banker
        since 2023-12, never private money."""
        person = mapping.normalize_person(
            {
                "id": "x",
                "firstPrivateMoneyDate": None,
                "firstMortgageBankerDate": "2023-12-14",
            }
        )
        self.assertEqual(person["graduation"]["status"], "institutional_from_start")


class MlsDerivedTests(SimpleTestCase):
    """George's Bowie loan, from the live payload on 2026-08-18."""

    BOWIE = {
        "id": "6508835f",
        "mortgageAmount": "280000.00",
        "recordingDate": "2025-11-12",
        "lenderName": "NQM Funding",
        "lenderType": "Mortgage Banker",
        "loanPurpose": "refinance",
        "isBusinessPurpose": True,
        "mlsSalePrice": 350000,
        "mlsSaleStatus": "sold",
        "mlsRentPrice": 4650,
        "mlsRentStatus": "off_market",
        "propertyAddresses": [
            {"id": "bef56a62", "addressFull": "4912 ROCKY SPRING LN, BOWIE, MD 20715"}
        ],
    }

    def test_ltv_is_loan_over_mls_sale_price(self):
        loan = mapping.normalize_loan(self.BOWIE)
        self.assertAlmostEqual(loan["ltv"], 0.8)

    def test_gross_yield_is_annualised_rent_over_price(self):
        loan = mapping.normalize_loan(self.BOWIE)
        self.assertAlmostEqual(loan["gross_yield"], 4650 * 12 / 350000)

    def test_missing_sale_price_yields_none_never_zero(self):
        """A 0% LTV reads as good news. It must never be fabricated."""
        loan = mapping.normalize_loan(dict(self.BOWIE, mlsSalePrice=None))
        self.assertIsNone(loan["ltv"])
        self.assertIsNone(loan["gross_yield"])

    def test_zero_sale_price_does_not_divide_by_zero(self):
        loan = mapping.normalize_loan(dict(self.BOWIE, mlsSalePrice=0))
        self.assertIsNone(loan["ltv"])

    def test_missing_rent_leaves_yield_none_but_keeps_ltv(self):
        loan = mapping.normalize_loan(dict(self.BOWIE, mlsRentPrice=None))
        self.assertIsNone(loan["gross_yield"])
        self.assertAlmostEqual(loan["ltv"], 0.8)

    def test_mls_raw_values_are_carried_through(self):
        loan = mapping.normalize_loan(self.BOWIE)
        self.assertEqual(loan["mls_sale_price"], 350000)
        self.assertEqual(loan["mls_rent_price"], 4650)
        self.assertEqual(loan["mls_sale_status"], "sold")

    def test_no_dscr_key_is_produced(self):
        """The feed has no interest rate, so a payment cannot be derived."""
        loan = mapping.normalize_loan(self.BOWIE)
        self.assertNotIn("dscr", loan)

    def test_satisfaction_date_is_read(self):
        loan = mapping.normalize_loan(dict(self.BOWIE, satisfactionDate="2025-10-17"))
        self.assertEqual(loan["satisfaction_date"], "2025-10-17")
        self.assertFalse(loan["is_open"])

    def test_a_loan_with_no_satisfaction_is_open(self):
        self.assertTrue(mapping.normalize_loan(self.BOWIE)["is_open"])

    def test_a_satisfied_status_closes_the_loan_even_without_a_date(self):
        """status and is_open must never disagree on the same row."""
        loan = mapping.normalize_loan(dict(self.BOWIE, loanStatus="satisfied"))
        self.assertEqual(loan["status"], "satisfied")
        self.assertFalse(loan["is_open"])

    def test_a_superseded_or_foreclosed_status_also_closes_the_loan(self):
        for status in ("superseded", "foreclosed"):
            with self.subTest(status=status):
                loan = mapping.normalize_loan(dict(self.BOWIE, loanStatus=status))
                self.assertFalse(loan["is_open"])

    def test_an_open_status_with_no_satisfaction_date_stays_open(self):
        loan = mapping.normalize_loan(dict(self.BOWIE, loanStatus="open"))
        self.assertTrue(loan["is_open"])

    def test_property_rows_carry_the_mls_block_too(self):
        row = mapping.normalize_property(
            {"mlsSalePrice": 350000, "mlsRentPrice": 4650}
        )
        self.assertEqual(row["mls_sale_price"], 350000)
        self.assertAlmostEqual(row["gross_yield"], 4650 * 12 / 350000)


class RatioHardeningTests(SimpleTestCase):
    """Adversarial inputs to _ratio directly -- the two call sites both pass
    through _num() first, but this module's whole philosophy is that a wrong
    upstream assumption degrades a column rather than being trusted blindly.
    """

    def test_string_zero_denominator_does_not_fabricate_a_ratio(self):
        """"0" is truthy, so a naive `not denominator` guard misses it."""
        self.assertIsNone(mapping._ratio(100, "0"))

    def test_negative_numerator_degrades_to_none(self):
        self.assertIsNone(mapping._ratio(-280000, 350000))

    def test_negative_denominator_degrades_to_none(self):
        self.assertIsNone(mapping._ratio(280000, -350000))

    def test_nan_numerator_degrades_to_none(self):
        self.assertIsNone(mapping._ratio(float("nan"), 100))

    def test_nan_denominator_degrades_to_none(self):
        self.assertIsNone(mapping._ratio(100, float("nan")))

    def test_infinite_values_degrade_to_none(self):
        self.assertIsNone(mapping._ratio(float("inf"), 100))
        self.assertIsNone(mapping._ratio(100, float("inf")))

    def test_ordinary_string_numbers_still_compute(self):
        self.assertAlmostEqual(mapping._ratio("280000", "350000"), 0.8)

    def test_a_zero_numerator_is_missing_data_not_a_zero_ratio(self):
        """Both callers divide a quantity that cannot legitimately be zero: a
        $0 mortgage is not a loan at 0% LTV, and $0 rent is not a property
        yielding 0%. Returning 0.0 would put the most flattering number on
        screen for the case where we know the least."""
        self.assertIsNone(mapping._ratio(0, 350000))
        self.assertIsNone(mapping._ratio("0", 350000))

    def test_a_zero_loan_amount_renders_no_ltv(self):
        loan = mapping.normalize_loan({"mortgageAmount": 0, "mlsSalePrice": 350000})
        self.assertIsNone(loan["ltv"])

    def test_a_zero_rent_renders_no_yield(self):
        prop = mapping.normalize_property({"mlsSalePrice": 350000, "mlsRentPrice": 0})
        self.assertIsNone(prop["gross_yield"])


class OwnerNamesForTests(SimpleTestCase):
    """owner_names_for() is what source.py calls instead of reaching into
    mapping._get / PERSON_NAME / ENTITY_NAME directly."""

    def test_person_name_plus_entity_names(self):
        person = {"id": "x", "name": "George Kartozia"}
        entities = [{"name": "Viceroy Capital Partners Inc"}, {"name": "BSI Holdings LLC"}]
        names = mapping.owner_names_for(person, entities)
        self.assertEqual(
            names,
            ["George Kartozia", "Viceroy Capital Partners Inc", "BSI Holdings LLC"],
        )

    def test_no_entities_yields_just_the_person(self):
        self.assertEqual(mapping.owner_names_for({"name": "George Kartozia"}, []), [
            "George Kartozia"
        ])

    def test_none_entities_does_not_raise(self):
        self.assertEqual(mapping.owner_names_for({"name": "George Kartozia"}, None), [
            "George Kartozia"
        ])

    def test_missing_person_name_is_dropped_not_none(self):
        self.assertEqual(mapping.owner_names_for({"id": "x"}, [{"name": "Acme LLC"}]), [
            "Acme LLC"
        ])

    def test_non_dict_entities_are_skipped(self):
        person = {"name": "George Kartozia"}
        names = mapping.owner_names_for(person, ["not-a-dict", None, {"name": "Acme LLC"}])
        self.assertEqual(names, ["George Kartozia", "Acme LLC"])

    def test_result_feeds_normalize_properties_end_to_end(self):
        person = {"name": "George Kartozia"}
        entities = [{"name": "Viceroy Capital Partners Inc"}]
        names = mapping.owner_names_for(person, entities)
        rows = mapping.normalize_properties(
            [GranteeRuleTests.HIS, GranteeRuleTests.THEIRS], owner_names=names
        )
        self.assertEqual([r["is_own_holding"] for r in rows], [True, False])


class GranteeRuleTests(SimpleTestCase):
    """Both rows are real: George's holding, and the onward sale that
    succeeded it. Rendering the second as "his property" is wrong."""

    HIS = {
        "addressFull": "1316 PLEASANT VALLEY RD, WESTMINSTER, MD 21158",
        "grantees": ["VICEROY CAPITAL PARTNERS INC"],
        "startDate": "2024-03-21",
        "endDate": "2024-10-27",
        "soldConsideration": 395000,
    }
    THEIRS = {
        "addressFull": "1316 PLEASANT VALLEY RD, WESTMINSTER, MD 21158",
        "grantees": ["HANNAH NARCROSS", "COREY RICE"],
        "startDate": "2024-10-28",
        "endDate": None,
        "totalConsideration": 395000,
    }
    OWNER_NAMES = ["GEORGE KARTOZIA", "VICEROY CAPITAL PARTNERS INC", "BSI HOLDINGS LLC"]

    def test_entity_grantee_marks_the_row_as_his_holding(self):
        rows = mapping.normalize_properties([self.HIS], owner_names=self.OWNER_NAMES)
        self.assertTrue(rows[0]["is_own_holding"])

    def test_a_third_party_grantee_is_an_onward_sale(self):
        rows = mapping.normalize_properties([self.THEIRS], owner_names=self.OWNER_NAMES)
        self.assertFalse(rows[0]["is_own_holding"])

    def test_matching_is_case_and_whitespace_insensitive(self):
        row = dict(self.HIS, grantees=["  viceroy capital partners inc  "])
        rows = mapping.normalize_properties([row], owner_names=self.OWNER_NAMES)
        self.assertTrue(rows[0]["is_own_holding"])

    def test_entity_grantees_are_matched_too(self):
        row = {
            "addressFull": "X",
            "grantees": [],
            "entityGrantees": ["VICEROY CAPITAL PARTNERS INC"],
        }
        rows = mapping.normalize_properties([row], owner_names=self.OWNER_NAMES)
        self.assertTrue(rows[0]["is_own_holding"])

    def test_without_owner_names_nothing_is_claimed_either_way(self):
        """Absent the person's own names we cannot tell, and must not guess."""
        rows = mapping.normalize_properties([self.THEIRS])
        self.assertIsNone(rows[0]["is_own_holding"])

    def test_both_rows_survive_normalization(self):
        rows = mapping.normalize_properties(
            [self.HIS, self.THEIRS], owner_names=self.OWNER_NAMES
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["is_own_holding"] for r in rows], [True, False])
