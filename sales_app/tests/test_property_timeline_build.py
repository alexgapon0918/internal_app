"""Payload -> ordered events. No database, no vendor, no Django models.

SimpleTestCase on purpose: build_timeline is a pure function and these tests
must stay runnable without isa_test_db.

The fixtures are the same real-vendor-response-with-identifying-values-replaced
files test_property_deed.py uses. They carry the full 86-key payload, so
saleHistory and mortgageHistory are real vendor shapes, not hand-written
guesses.
"""

import json
from pathlib import Path

from django.test import SimpleTestCase

from sales_app.property_timeline import build_timeline

FIXTURES = Path(__file__).parent / "fixtures"
HIT = json.loads((FIXTURES / "property_detail_hit.json").read_text(encoding="utf-8"))
NO_MORTGAGE = json.loads(
    (FIXTURES / "property_detail_no_mortgage.json").read_text(encoding="utf-8")
)
NOT_FOUND = json.loads(
    (FIXTURES / "property_detail_not_found.json").read_text(encoding="utf-8")
)


def payload_with(sales=None, mortgages=None, **extra):
    """A minimal payload carrying only what a given rule needs."""
    data = {"saleHistory": sales or [], "mortgageHistory": mortgages or []}
    data.update(extra)
    return {"data": data}


class EventOrderingTests(SimpleTestCase):
    def test_events_come_back_in_date_order(self):
        result = build_timeline(HIT, "QUINN", "SAMPLE")
        dates = [e["date"] for e in result["events"] if e["date"]]
        self.assertEqual(dates, sorted(dates))

    def test_an_undated_event_sorts_last_not_first(self):
        result = build_timeline(
            payload_with(
                sales=[{"saleDate": "2020-01-01T00:00:00.000Z", "buyerNames": "A SAMPLE"}],
                mortgages=[{"amount": 1000, "documentDate": None}],
            ),
            "A",
            "SAMPLE",
        )
        self.assertIsNone(result["events"][-1]["date"])

    def test_every_event_has_the_same_keys(self):
        result = build_timeline(HIT, "QUINN", "SAMPLE")
        shapes = {tuple(sorted(e)) for e in result["events"]}
        self.assertEqual(len(shapes), 1, "events must share one shape")


class OwnershipBoundaryTests(SimpleTestCase):
    """Rule 1: saleHistory is the property's life, not the client's."""

    def test_ownership_starts_at_the_clients_first_purchase(self):
        result = build_timeline(
            payload_with(
                sales=[
                    {"saleDate": "1998-03-02T00:00:00.000Z", "buyerNames": "OLD OWNER"},
                    {"saleDate": "2012-06-01T00:00:00.000Z", "buyerNames": "QUINN A SAMPLE"},
                ]
            ),
            "QUINN",
            "SAMPLE",
        )
        self.assertEqual(result["owned_from"], "2012-06-01")

    def test_a_sale_before_our_client_is_marked_not_theirs(self):
        result = build_timeline(
            payload_with(
                sales=[
                    {"saleDate": "1998-03-02T00:00:00.000Z", "buyerNames": "OLD OWNER"},
                    {"saleDate": "2012-06-01T00:00:00.000Z", "buyerNames": "QUINN A SAMPLE"},
                ]
            ),
            "QUINN",
            "SAMPLE",
        )
        by_date = {e["date"]: e for e in result["events"]}
        self.assertFalse(by_date["1998-03-02"]["mine"])
        self.assertTrue(by_date["2012-06-01"]["mine"])

    def test_a_loan_older_than_the_purchase_belonged_to_the_previous_owner(self):
        result = build_timeline(
            payload_with(
                sales=[{"saleDate": "2012-06-01T00:00:00.000Z", "buyerNames": "QUINN A SAMPLE"}],
                mortgages=[{"amount": 90000, "documentDate": "1999-01-04T00:00:00.000Z"}],
            ),
            "QUINN",
            "SAMPLE",
        )
        by_date = {e["date"]: e for e in result["events"]}
        self.assertFalse(by_date["1999-01-04"]["mine"])


class NameMatchingTests(SimpleTestCase):
    """_names_overlap matches on surname alone for ordinary deed names.
    That is deliberate (see its docstring) -- these tests pin both the
    behaviour it buys us and the cost it accepts, so neither gets "fixed"
    by accident.
    """

    def test_a_spouse_only_deed_counts_as_the_households_purchase(self):
        result = build_timeline(
            payload_with(
                sales=[{"saleDate": "2015-04-10T00:00:00.000Z", "buyerNames": "MARY SAMPLE"}]
            ),
            "QUINN",
            "SAMPLE",
        )
        self.assertTrue(result["events"][0]["mine"])
        self.assertEqual(result["owned_from"], "2015-04-10")

    def test_an_unrelated_same_surname_owner_also_matches_a_known_limitation(self):
        """Documents a known limitation, not desired behaviour: a prior
        owner who happens to share the client's surname also matches.
        Tightening the matcher to require the first name would break the
        spouse-only-deed case above, which is real -- so this stays.
        """
        result = build_timeline(
            payload_with(
                sales=[
                    {
                        "saleDate": "2001-07-19T00:00:00.000Z",
                        "buyerNames": "JOHN ROBERT SAMPLE",
                    }
                ]
            ),
            "QUINN",
            "SAMPLE",
        )
        self.assertTrue(result["events"][0]["mine"])

    def test_a_different_surname_never_matches(self):
        result = build_timeline(
            payload_with(
                sales=[{"saleDate": "2001-07-19T00:00:00.000Z", "buyerNames": "JOHN HERNANDEZ"}]
            ),
            "QUINN",
            "SAMPLE",
        )
        self.assertFalse(result["events"][0]["mine"])


class ConveyanceTests(SimpleTestCase):
    """A conveyance is not a purchase. The Aguilar/Gatewood lesson."""

    def test_an_affidavit_of_death_is_a_transfer_not_a_purchase(self):
        result = build_timeline(
            payload_with(
                sales=[
                    {
                        "saleDate": "2019-08-14T00:00:00.000Z",
                        "buyerNames": "QUINN A SAMPLE",
                        "documentType": "Affidavit of Death",
                    }
                ]
            ),
            "QUINN",
            "SAMPLE",
        )
        self.assertEqual(result["events"][0]["kind"], "transfer_in")

    def test_a_grant_deed_is_a_purchase(self):
        result = build_timeline(
            payload_with(
                sales=[
                    {
                        "saleDate": "2019-08-14T00:00:00.000Z",
                        "buyerNames": "QUINN A SAMPLE",
                        "documentType": "Grant Deed",
                    }
                ]
            ),
            "QUINN",
            "SAMPLE",
        )
        self.assertEqual(result["events"][0]["kind"], "purchase")

    def test_a_sale_where_our_client_is_the_seller_is_an_exit(self):
        result = build_timeline(
            payload_with(
                sales=[
                    {
                        "saleDate": "2021-02-01T00:00:00.000Z",
                        "sellerNames": "QUINN A SAMPLE",
                        "buyerNames": "OPENDOOR PROPERTY TRUST",
                    }
                ]
            ),
            "QUINN",
            "SAMPLE",
        )
        self.assertEqual(result["events"][0]["kind"], "sale_out")


class LoanClassificationTests(SimpleTestCase):
    """Rule 2: documentNumber joins a sale to the loan that bought the house."""

    def test_a_loan_sharing_a_sales_document_number_is_the_purchase_loan(self):
        result = build_timeline(
            payload_with(
                sales=[
                    {
                        "saleDate": "2012-06-01T00:00:00.000Z",
                        "buyerNames": "QUINN A SAMPLE",
                        "documentNumber": "DOC-1",
                    }
                ],
                mortgages=[
                    {
                        "amount": 320000,
                        "documentDate": "2012-06-20T00:00:00.000Z",
                        "documentNumber": "DOC-1",
                    }
                ],
            ),
            "QUINN",
            "SAMPLE",
        )
        kinds = {e["kind"] for e in result["events"]}
        self.assertIn("purchase_loan", kinds)

    def test_a_same_day_loan_is_the_purchase_loan_when_the_number_is_blank(self):
        result = build_timeline(
            payload_with(
                sales=[
                    {"saleDate": "2012-06-01T00:00:00.000Z", "buyerNames": "QUINN A SAMPLE"}
                ],
                mortgages=[{"amount": 320000, "documentDate": "2012-06-01T00:00:00.000Z"}],
            ),
            "QUINN",
            "SAMPLE",
        )
        kinds = {e["kind"] for e in result["events"]}
        self.assertIn("purchase_loan", kinds)

    def test_an_unrelated_later_loan_is_a_refinance(self):
        result = build_timeline(
            payload_with(
                sales=[
                    {
                        "saleDate": "2012-06-01T00:00:00.000Z",
                        "buyerNames": "QUINN A SAMPLE",
                        "documentNumber": "DOC-1",
                    }
                ],
                mortgages=[
                    {
                        "amount": 280000,
                        "documentDate": "2018-09-14T00:00:00.000Z",
                        "documentNumber": "DOC-9",
                    }
                ],
            ),
            "QUINN",
            "SAMPLE",
        )
        by_date = {e["date"]: e for e in result["events"]}
        self.assertEqual(by_date["2018-09-14"]["kind"], "refinance")

    def test_a_heloc_is_a_second_lien_even_when_labelled_position_first(self):
        """The vendor mislabels these. loanType wins over position."""
        result = build_timeline(
            payload_with(
                mortgages=[
                    {
                        "amount": 156000,
                        "documentDate": "2019-06-20T00:00:00.000Z",
                        "loanType": "Credit Line",
                        "position": "First",
                    }
                ]
            ),
            "QUINN",
            "SAMPLE",
        )
        self.assertEqual(result["events"][0]["kind"], "second")


class DeduplicationTests(SimpleTestCase):
    def test_one_loan_recorded_twice_appears_once(self):
        entry = {
            "amount": 320000,
            "documentDate": "2012-06-20T00:00:00.000Z",
            "lenderName": "Rocket Mortgage Llc",
        }
        result = build_timeline(
            payload_with(mortgages=[dict(entry, documentNumber="A"), dict(entry, documentNumber="B")]),
            "QUINN",
            "SAMPLE",
        )
        self.assertEqual(len(result["events"]), 1)


class EmptyAndBrokenPayloadTests(SimpleTestCase):
    def test_a_not_found_payload_yields_no_events_and_does_not_raise(self):
        result = build_timeline(NOT_FOUND, "QUINN", "SAMPLE")
        self.assertEqual(result["events"], [])

    def test_a_property_with_no_mortgage_still_yields_its_sales(self):
        result = build_timeline(NO_MORTGAGE, "QUINN", "SAMPLE")
        self.assertEqual(len(result["events"]), 1)

    def test_none_payload_yields_an_empty_timeline(self):
        result = build_timeline(None, "QUINN", "SAMPLE")
        self.assertEqual(result["events"], [])
        self.assertIsNone(result["owned_from"])


class HeadlineFactTests(SimpleTestCase):
    def test_estimated_value_and_balance_are_surfaced(self):
        result = build_timeline(HIT, "QUINN", "SAMPLE")
        self.assertEqual(result["value_now"], 699000)
        self.assertEqual(result["balance_now"], 429000)

    def test_only_true_event_flags_are_kept(self):
        result = build_timeline(
            payload_with(preForeclosure=True, death=False, auction=None),
            "QUINN",
            "SAMPLE",
        )
        self.assertEqual(result["flags"], ["preForeclosure"])

    def test_the_deed_rate_is_carried_onto_the_event(self):
        """reconcile() compares this field. If build drops it, every rate
        comparison silently reports 'not comparable' forever."""
        result = build_timeline(
            payload_with(
                mortgages=[
                    {
                        "amount": 362051,
                        "documentDate": "2012-06-20T00:00:00.000Z",
                        "interestRate": 6.375,
                    }
                ]
            ),
            "QUINN",
            "SAMPLE",
        )
        self.assertEqual(result["events"][0]["interest_rate"], 6.375)

    def test_a_non_numeric_property_count_falls_back_to_one(self):
        result = build_timeline(
            payload_with(linkedProperties={"totalOwned": "N/A"}),
            "QUINN",
            "SAMPLE",
        )
        self.assertEqual(result["properties_owned"], 1)
