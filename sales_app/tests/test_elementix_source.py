"""Tests for the live/fixture source layer and the mapping it feeds.

Two properties matter more than the rest:

* fixture data is ALWAYS labelled as fixture data. A prototype that silently
  shows invented investors is worse than one that shows nothing.
* only an auth failure falls back. A timeout or a 5xx is a real outage and
  must surface as an error rather than quietly becoming three fake investors.
"""

from unittest import mock

from django.test import SimpleTestCase, override_settings

from sales_app.utils.elementix import fixtures, mapping, source
from sales_app.utils.elementix.errors import ElementixAuthError, ElementixError


class ModeTests(SimpleTestCase):
    def test_fixture_mode_sends_no_request(self):
        with mock.patch("sales_app.utils.elementix.source.mode", return_value="fixture"):
            with mock.patch("sales_app.utils.elementix.source.get_rows") as get_rows:
                result = source.search_people({"state": "TX"})
        get_rows.assert_not_called()
        self.assertEqual(result["source"], source.FIXTURE)
        self.assertTrue(result["people"])

    def test_fixture_result_always_carries_a_notice(self):
        with mock.patch("sales_app.utils.elementix.source.mode", return_value="fixture"):
            result = source.search_people({})
        self.assertTrue(result["notice"], "fixture data must never be unlabelled")

    def test_auth_failure_falls_back_to_fixture_in_auto_mode(self):
        with mock.patch("sales_app.utils.elementix.source.mode", return_value="auto"):
            with mock.patch(
                "sales_app.utils.elementix.source.is_configured", return_value=True
            ):
                with mock.patch(
                    "sales_app.utils.elementix.source.get_rows",
                    side_effect=ElementixAuthError("key rejected"),
                ):
                    result = source.search_people({"state": "TX"})
        self.assertEqual(result["source"], source.FIXTURE)
        self.assertIn("key rejected", result["notice"])

    def test_auth_failure_raises_in_live_mode(self):
        with mock.patch("sales_app.utils.elementix.source.mode", return_value="live"):
            with mock.patch(
                "sales_app.utils.elementix.source.is_configured", return_value=True
            ):
                with mock.patch(
                    "sales_app.utils.elementix.source.get_rows",
                    side_effect=ElementixAuthError("key rejected"),
                ):
                    with self.assertRaises(ElementixAuthError):
                        source.search_people({})

    def test_a_real_outage_does_not_become_fake_investors(self):
        """A 5xx or timeout must propagate. Falling back here would present
        invented data as an answer during an outage."""
        with mock.patch("sales_app.utils.elementix.source.mode", return_value="auto"):
            with mock.patch(
                "sales_app.utils.elementix.source.is_configured", return_value=True
            ):
                with mock.patch(
                    "sales_app.utils.elementix.source.get_rows",
                    side_effect=ElementixError("Elementix returned HTTP 503."),
                ):
                    with self.assertRaises(ElementixError):
                        source.search_people({})

    def test_live_success_is_labelled_live_with_no_notice(self):
        raw = [fixtures.search_people({})[0]]
        with mock.patch("sales_app.utils.elementix.source.mode", return_value="auto"):
            with mock.patch(
                "sales_app.utils.elementix.source.is_configured", return_value=True
            ):
                with mock.patch(
                    "sales_app.utils.elementix.source.get_rows",
                    return_value=(raw, None),
                ):
                    result = source.search_people({})
        self.assertEqual(result["source"], source.LIVE)
        self.assertIsNone(result["notice"])

    def test_missing_key_falls_back_to_fixture_in_auto_mode_on_a_laptop(self):
        """DEBUG only. In production an unconfigured auto mode refuses --
        see AutoModeRefusesFixturesInProductionTests."""
        with override_settings(DEBUG=True):
            with mock.patch(
                "sales_app.utils.elementix.source.mode", return_value="auto"
            ):
                with mock.patch(
                    "sales_app.utils.elementix.source.is_configured", return_value=False
                ):
                    result = source.search_people({"state": "TX"})
        self.assertEqual(result["source"], source.FIXTURE)
        self.assertIn("No Elementix API key", result["notice"])

    def test_missing_key_raises_in_live_mode(self):
        with mock.patch("sales_app.utils.elementix.source.mode", return_value="live"):
            with mock.patch(
                "sales_app.utils.elementix.source.is_configured", return_value=False
            ):
                with self.assertRaises(ElementixAuthError):
                    source.search_people({})


class LiveParamTests(SimpleTestCase):
    def test_empty_state_is_omitted_not_sent_blank(self):
        params = source._live_params({"state": ""})
        self.assertNotIn(source.PARAM_STATE, params)

    def test_state_is_upper_cased(self):
        params = source._live_params({"state": "tx"})
        self.assertEqual(params[source.PARAM_STATE], "TX")

    def test_state_parameter_is_singular(self):
        """Verified live 2026-08-14: `states=TX` (plural) is ignored silently
        and returns Florida investors. Only `state` filters. This assertion is
        the guard against someone "fixing" it back to the plural."""
        self.assertEqual(source.PARAM_STATE, "state")

    def test_unproven_filters_are_never_sent(self):
        """No loan-count / lender-type / window parameter was found to work on
        /people. Sending one would be ignored silently, which reads as a
        working filter. If one is ever added it must be proven first."""
        params = source._live_params(
            {"state": "TX", "min_loan_count": 5, "lender_type": "Bank", "window_months": 12}
        )
        self.assertEqual(set(params), {source.PARAM_STATE, source.PARAM_PAGE, source.PARAM_PER_PAGE})

    def test_no_blocked_parameter_is_ever_constructed(self):
        params = source._live_params({"state": "TX"})
        self.assertNotIn("hasHispanicName", params)
        self.assertNotIn("gender", params)


class MappingTests(SimpleTestCase):
    """The fixture is raw vendor JSON, so these exercise the real normalizers."""

    def test_detail_state_key_is_read_too(self):
        """The list row says personState; the detail object says state."""
        self.assertEqual(mapping.normalize_person({"state": "TX"})["state"], "TX")
        self.assertEqual(
            mapping.normalize_person({"personState": "FL"})["state"], "FL"
        )

    def test_loan_addresses_are_objects_not_strings(self):
        """propertyAddresses is a list of {id, addressFull}. Assuming strings
        silently dropped every address."""
        loan = mapping.normalize_loan(
            {"propertyAddresses": [{"id": "a1", "addressFull": "1 Main St"}]}
        )
        self.assertEqual(loan["addresses"], ["1 Main St"])

    def test_loan_addresses_tolerate_plain_strings_too(self):
        loan = mapping.normalize_loan({"propertyAddresses": ["2 Oak Ave"]})
        self.assertEqual(loan["addresses"], ["2 Oak Ave"])

    def test_property_uses_confirmed_field_names(self):
        prop = mapping.normalize_property(
            {
                "addressFull": "3 Elm Rd",
                "grantees": ["ACME LLC"],
                "startDate": "2026-01-01",
                "totalConsideration": "512000.00",
            }
        )
        self.assertEqual(prop["address"], "3 Elm Rd")
        self.assertEqual(prop["owner"], "ACME LLC")
        self.assertEqual(prop["consideration"], 512000.0)

    def test_person_normalizes_from_raw_fixture(self):
        person = mapping.normalize_person(fixtures.get_person(
            "f1a2b3c4-0000-4000-8000-000000000001"
        ))
        self.assertEqual(person["name"], "Marcus Delgado")
        self.assertEqual(person["loan_count"], 41)
        self.assertEqual(person["entity_count"], 3)
        # Private money in 2017, institutional (a debt fund) in 2021 --
        # graduated_to_bank was a bare bool(firstBankDate) that made the same
        # claim a different, wrong way; lender_graduation() replaced it.
        self.assertEqual(person["graduation"]["status"], "graduated")

    def test_missing_keys_degrade_instead_of_raising(self):
        """One wrong constant in mapping.py must cost a column, not the page."""
        person = mapping.normalize_person({"name": "Only A Name"})
        self.assertEqual(person["name"], "Only A Name")
        self.assertEqual(person["loan_count"], 0)
        self.assertEqual(person["entity_count"], 0)

    def test_normalize_person_tolerates_a_non_dict(self):
        self.assertEqual(mapping.normalize_person({})["name"], "(unnamed)")
        self.assertEqual(mapping.normalize_people([None, "x", {}]), [
            mapping.normalize_person({})
        ])

    def test_numeric_strings_are_parsed(self):
        person = mapping.normalize_person({"totalVolume": "$1,200,000"})
        self.assertEqual(person["total_volume"], 1200000.0)

    def test_signature_provenance_carries_the_count(self):
        entities = mapping.normalize_entities(
            fixtures.get_entities("f1a2b3c4-0000-4000-8000-000000000001")
        )
        chips = entities[0]["provenance"]
        signature = next(c for c in chips if c["kind"] == "signature")
        self.assertEqual(signature["count"], 218)
        self.assertEqual(signature["label"], "Signature x218")
        self.assertEqual(signature["strength"], "strongest")

    def test_provenance_is_ordered_strongest_first(self):
        entity = mapping.normalize_entity(
            {
                "name": "X",
                "elementixSigner": True,
                "elementixSignerCount": 3,
                "sosOfficer": True,
                "researchLinked": True,
            }
        )
        self.assertEqual(
            [c["kind"] for c in entity["provenance"]], ["signature", "sos", "research"]
        )

    def test_an_unexplained_link_yields_no_chips(self):
        """A link with no stated mechanism must be visibly different from a
        signature-verified one, not rendered identically."""
        entity = mapping.normalize_entity(
            {"name": "BAYOU BEND RENTALS LLC", "elementixSigner": False, "sosOfficer": False}
        )
        self.assertEqual(entity["provenance"], [])

    def test_loan_business_purpose_and_lender_type_survive(self):
        loans = mapping.normalize_loans(
            fixtures.get_loans("f1a2b3c4-0000-4000-8000-000000000001")
        )
        first = loans[0]
        self.assertEqual(first["lender_type"], "Private Money")
        self.assertTrue(first["is_business_purpose"])
        self.assertEqual(first["amount"], 410000)


class FixtureFilterTests(SimpleTestCase):
    def test_state_filter_applies(self):
        self.assertEqual(len(fixtures.search_people({"state": "CA"})), 0)
        self.assertEqual(len(fixtures.search_people({"state": "TX"})), 3)

    def test_min_loan_count_applies(self):
        rows = fixtures.search_people({"min_loan_count": 25})
        self.assertEqual(len(rows), 2)

    def test_results_are_sorted_by_volume_desc(self):
        rows = fixtures.search_people({})
        volumes = [r["totalVolume"] for r in rows]
        self.assertEqual(volumes, sorted(volumes, reverse=True))

    def test_detail_is_available_for_every_searchable_person(self):
        """A row you can see must be a row you can click."""
        for row in fixtures.search_people({}):
            self.assertIsNotNone(source._fixture_detail(row["id"], None))

    def test_unknown_person_returns_none(self):
        self.assertIsNone(source._fixture_detail("no-such-id", None))


class FixtureGranteeAndMlsIntegrationTests(SimpleTestCase):
    """source.py must actually pass owner_names= through to
    normalize_properties -- deleting that kwarg from both call sites would
    flip every property on every page to is_own_holding=None and the rest of
    the suite would stay green, so this is asserted directly."""

    PERSON_ID = "f1a2b3c4-0000-4000-8000-000000000001"

    def test_properties_contain_both_a_holding_and_an_onward_sale(self):
        detail = source._fixture_detail(self.PERSON_ID, None)
        holdings = [p["is_own_holding"] for p in detail["properties"]]
        self.assertIn(True, holdings)
        self.assertIn(False, holdings)

    def test_the_onward_sale_row_is_the_915_rosedale_buyer_row(self):
        detail = source._fixture_detail(self.PERSON_ID, None)
        onward = [
            p
            for p in detail["properties"]
            if p["is_own_holding"] is False
        ]
        self.assertEqual(len(onward), 1)
        self.assertIn("915 E Rosedale St", onward[0]["address"])
        self.assertIn("JORDAN MAYES", onward[0]["owner"])

    def test_a_loan_and_a_property_both_carry_a_computed_ltv_or_yield(self):
        """Task 5's MLS columns must not be dead in the fixture-mode demo."""
        detail = source._fixture_detail(self.PERSON_ID, None)
        self.assertTrue(any(loan["ltv"] is not None for loan in detail["loans"]))
        self.assertTrue(
            any(prop["gross_yield"] is not None for prop in detail["properties"])
        )


class FixtureSearchByNameTests(SimpleTestCase):
    """Direct tests of fixtures.search_by_name, independent of source.py.

    A single money-fidelity assertion here would have caught the
    personCurrentExposure/totalVolume mixup that shipped in commit d94e67e9.
    """

    def test_needle_filters_by_name_case_insensitively(self):
        rows = fixtures.search_by_name("delgado")
        self.assertEqual([r["name"] for r in rows if r["entityType"] == "person"], ["Marcus Delgado"])

    def test_non_matching_query_returns_empty(self):
        self.assertEqual(fixtures.search_by_name("Nobody Named This"), [])

    def test_search_row_exposure_matches_the_person_row_exposure(self):
        """personCurrentExposure must equal the same person's currentExposure
        on the /people fixture, not their totalVolume -- the two are
        different numbers and the search page must not contradict the
        people page for the same investor."""
        person = fixtures.get_person("f1a2b3c4-0000-4000-8000-000000000001")
        [search_row] = [
            r for r in fixtures.search_by_name("Delgado") if r["entityType"] == "person"
        ]
        self.assertEqual(search_row["personCurrentExposure"], person["currentExposure"])
        self.assertNotEqual(search_row["personCurrentExposure"], person["totalVolume"])

    def test_search_row_deed_count_matches_the_person_row(self):
        person = fixtures.get_person("f1a2b3c4-0000-4000-8000-000000000001")
        [search_row] = [
            r for r in fixtures.search_by_name("Delgado") if r["entityType"] == "person"
        ]
        self.assertEqual(search_row["deedCount"], person["deedCount"])

    def test_a_name_query_surfaces_the_company_row_too(self):
        """The fixture must be able to render the "hidden" line without
        spending a live request -- a fixture that only ever emits
        entityType="person" can never do that. A surname legitimately matches
        a company named after the person."""
        entity_types = {r["entityType"] for r in fixtures.search_by_name("Delgado")}
        self.assertIn("company", entity_types)

    def test_an_address_query_surfaces_the_address_row(self):
        """Reached by a query an operator would really type, not by appending
        an owner's surname to the address. A live /search address row's name
        IS the address -- substring matching is what put it in the results --
        so a fixture whose address carried a surname would be wrong in a way
        production never is."""
        entity_types = {r["entityType"] for r in fixtures.search_by_name("Arlington")}
        self.assertIn("address", entity_types)

    def test_the_address_row_name_is_only_an_address(self):
        rows = fixtures.search_by_name("Arlington")
        address = next(r for r in rows if r["entityType"] == "address")
        self.assertNotIn("LLC", address["name"])


class SearchByNameTests(SimpleTestCase):
    LIVE_BODY = {
        "results": [
            {
                "id": "288bc70d",
                "name": "GEORGE KARTOZIA",
                "entityType": "person",
                "state": "MD",
                "personCurrentExposure": 2000125,
                "mortgageCount": 16,
                "ownershipCount": 10,
            }
        ],
        "totalResults": 1,
    }

    def test_live_mode_posts_the_query_and_normalizes(self):
        with mock.patch("sales_app.utils.elementix.source.mode", return_value="live"):
            with mock.patch(
                "sales_app.utils.elementix.source.is_configured", return_value=True
            ):
                with mock.patch(
                    "sales_app.utils.elementix.source._post",
                    return_value=self.LIVE_BODY,
                ) as post:
                    result = source.search_by_name("George Kartozia")
        post.assert_called_once_with("/search", {"query": "George Kartozia"})
        self.assertEqual(result["source"], source.LIVE)
        self.assertEqual(result["people"][0]["name"], "GEORGE KARTOZIA")
        self.assertEqual(result["hidden"], 0)

    def test_blank_query_sends_no_request(self):
        with mock.patch("sales_app.utils.elementix.source._post") as post:
            result = source.search_by_name("   ")
        post.assert_not_called()
        self.assertEqual(result["people"], [])

    def test_fixture_mode_sends_no_request_and_is_labelled(self):
        with mock.patch("sales_app.utils.elementix.source.mode", return_value="fixture"):
            with mock.patch("sales_app.utils.elementix.source._post") as post:
                result = source.search_by_name("Delgado")
        post.assert_not_called()
        self.assertEqual(result["source"], source.FIXTURE)
        self.assertTrue(result["notice"], "fixture data must never be unlabelled")
        self.assertTrue(result["people"])

    def test_auth_failure_falls_back_to_fixture_in_auto_mode(self):
        with mock.patch("sales_app.utils.elementix.source.mode", return_value="auto"):
            with mock.patch(
                "sales_app.utils.elementix.source.is_configured", return_value=True
            ):
                with mock.patch(
                    "sales_app.utils.elementix.source._post",
                    side_effect=ElementixAuthError("key rejected"),
                ):
                    result = source.search_by_name("Delgado")
        self.assertEqual(result["source"], source.FIXTURE)
        self.assertIn("key rejected", result["notice"])

    def test_a_timeout_is_not_disguised_as_an_empty_result(self):
        with mock.patch("sales_app.utils.elementix.source.mode", return_value="auto"):
            with mock.patch(
                "sales_app.utils.elementix.source.is_configured", return_value=True
            ):
                with mock.patch(
                    "sales_app.utils.elementix.source._post",
                    side_effect=ElementixError("timeout"),
                ):
                    with self.assertRaises(ElementixError):
                        source.search_by_name("Delgado")

    def test_missing_key_falls_back_to_fixture_in_auto_mode_on_a_laptop(self):
        """DEBUG only -- production refuses. See
        AutoModeRefusesFixturesInProductionTests."""
        with override_settings(DEBUG=True):
            with mock.patch(
                "sales_app.utils.elementix.source.mode", return_value="auto"
            ):
                with mock.patch(
                    "sales_app.utils.elementix.source.is_configured", return_value=False
                ):
                    result = source.search_by_name("Delgado")
        self.assertEqual(result["source"], source.FIXTURE)
        self.assertIn("No Elementix API key", result["notice"])

    def test_missing_key_raises_in_live_mode(self):
        with mock.patch("sales_app.utils.elementix.source.mode", return_value="live"):
            with mock.patch(
                "sales_app.utils.elementix.source.is_configured", return_value=False
            ):
                with self.assertRaises(ElementixAuthError):
                    source.search_by_name("Delgado")


class SegmentSizeFailureTests(SimpleTestCase):
    """segment_size() promises that a missing count never blocks the search.

    It caught ElementixError without importing the name, so every non-auth
    vendor failure raised NameError instead -- and views.py catches
    ElementixError, not NameError, so a timeout during the free scope=count
    call 500'd the whole search page rather than dropping one number off it.
    Regression test for that import.
    """

    def test_a_vendor_error_yields_no_count_rather_than_blowing_up(self):
        with mock.patch("sales_app.utils.elementix.source.mode", return_value="live"):
            with mock.patch(
                "sales_app.utils.elementix.source.is_configured", return_value=True
            ):
                with mock.patch(
                    "sales_app.utils.elementix.source._get",
                    side_effect=ElementixError("timeout"),
                ):
                    self.assertIsNone(source.segment_size({"state": "MD"}))

    def test_an_auth_error_also_yields_no_count(self):
        """ElementixAuthError subclasses ElementixError, so the same guard
        swallows it too. The search call makes its own decision about a dead
        key; the count is not the place to surface one."""
        with mock.patch("sales_app.utils.elementix.source.mode", return_value="live"):
            with mock.patch(
                "sales_app.utils.elementix.source.is_configured", return_value=True
            ):
                with mock.patch(
                    "sales_app.utils.elementix.source._get",
                    side_effect=ElementixAuthError("key rejected"),
                ):
                    self.assertIsNone(source.segment_size({"state": "MD"}))


class AutoModeRefusesFixturesInProductionTests(SimpleTestCase):
    """Fixture people must never reach a real portal page.

    `auto` with no API key served fixtures everywhere, so deploying this
    feature without setting ELEMENTIX_API_KEY would have shown reps invented
    investors on a live page -- a banner is not enough when the numbers look
    real and a rep can act on them. DEBUG separates the two cases: a laptop
    gets the convenience, production gets a refusal it cannot miss.

    ELEMENTIX_MODE=fixture is untouched: that is a deliberate operator choice,
    not an accident of deployment.
    """

    def _unconfigured(self, mode_value="auto"):
        return (
            mock.patch("sales_app.utils.elementix.source.mode", return_value=mode_value),
            mock.patch("sales_app.utils.elementix.source.is_configured", return_value=False),
        )

    def test_auto_and_unconfigured_refuses_when_debug_is_off(self):
        m, c = self._unconfigured()
        with override_settings(DEBUG=False), m, c:
            with self.assertRaises(ElementixAuthError):
                source.search_people({"state": "TX"})

    def test_auto_and_unconfigured_still_serves_fixtures_in_debug(self):
        m, c = self._unconfigured()
        with override_settings(DEBUG=True), m, c:
            result = source.search_people({"state": "TX"})
        self.assertEqual(result["source"], source.FIXTURE)

    def test_explicit_fixture_mode_is_honoured_even_in_production(self):
        """An operator who sets ELEMENTIX_MODE=fixture meant it."""
        with override_settings(DEBUG=False):
            with mock.patch(
                "sales_app.utils.elementix.source.mode", return_value="fixture"
            ):
                result = source.search_people({"state": "TX"})
        self.assertEqual(result["source"], source.FIXTURE)

    def test_person_lookup_refuses_too(self):
        m, c = self._unconfigured()
        with override_settings(DEBUG=False), m, c:
            with self.assertRaises(ElementixAuthError):
                source.search_by_name("George")
