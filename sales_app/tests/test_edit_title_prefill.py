"""The Edit page's "Fill blanks from title" button.

A rep editing a client can pull six fields from the client's title record
(PropertyRecord) into the form: lender, current rate, original loan amount,
original loan date, term and home market value. The button only fills blank
fields and saves nothing; the rep reviews and presses Save.

What is offered, and when (Zaur's review on PR #461):

* only for a client positively named as a current owner -- fails closed,
  which also rules out a client who has sold;
* only from a record pulled within TITLE_FILL_MAX_AGE_DAYS;
* loan fields only when exactly one entry is marked as the first mortgage;
* every value in the format save_user_edit_view parses.

And what a save records: a title-filled value saved unchanged gets a
FieldProvenance row with source RECORD; a later hand edit removes it.
"""

import datetime
import json
import re
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from django.utils import timezone

from sales_app.completeness.deed import pinned_first_mortgage
from sales_app.models import FieldProvenance, FinancialStatus, PropertyRecord, Users
from sales_app.services import MANUAL_SOURCE
from sales_app.tests.test_user_edit_row_selection import SignedInRepTestCase
from sales_app.views import TITLE_FILL_MAX_AGE_DAYS, _title_fill_for, _title_prefill


def _loan(**fields):
    entry = {
        "position": "First",
        "loanType": "Va",
        "loanTypeCode": "VA",
        "lenderName": "UMC MORTGAGE",
        "amount": 254000,
        "interestRate": 6.375,
        "term": "360",
        "documentDate": "2020-04-27T00:00:00.000Z",
        "recordingDate": "2020-05-04T00:00:00.000Z",
    }
    entry.update(fields)
    return entry


def _payload(owners=("DAVID E GALLAGHER",), loans=None, estimated_value=412500, last_sale=None):
    owner_info = {}
    for field, name in zip(("owner1FullName", "owner2FullName"), owners):
        owner_info[field] = name
    data = {
        "ownerInfo": owner_info,
        "currentMortgages": [_loan()] if loans is None else loans,
        "estimatedValue": estimated_value,
    }
    if last_sale is not None:
        data["lastSale"] = last_sale
    return {"data": data}


CLIENT = SimpleNamespace(user_id=1, first_name="David", last_name="Gallagher")


def _fill(payload, fetched_days_ago=1, client=CLIENT):
    record = SimpleNamespace(
        payload=payload,
        fetched_at=timezone.now() - datetime.timedelta(days=fetched_days_ago),
    )
    with patch("sales_app.views._property_record_for", return_value=record):
        return _title_fill_for(client)


class TitlePrefillValuesTests(SimpleTestCase):
    """_title_prefill: deed columns -> Edit form values."""

    def test_a_full_set_of_columns_fills_all_six_fields_in_save_format(self):
        columns = {
            "lender_name": "UMC MORTGAGE",
            "interest_rate": Decimal("6.375"),
            "loan_amount": Decimal("254000.00"),
            "document_date": "2020-04-27T00:00:00.000Z",
            "term_months": 360,
            "estimated_value": Decimal("412500.00"),
        }
        self.assertEqual(
            _title_prefill(columns),
            {
                "lender": "UMC MORTGAGE",
                "mortgage_current_rate": "6.375",
                "original_loan_amount": "254000",
                # MM/DD/YYYY: what save_user_edit_view strptime's.
                "original_loan_date": "04/27/2020",
                "mortgage_current_term_length": "360",
                "home_market_value": "412500",
            },
        )

    def test_missing_values_are_left_out_not_blanked(self):
        self.assertEqual(_title_prefill({"lender_name": "UMC MORTGAGE"}), {"lender": "UMC MORTGAGE"})

    def test_the_loan_date_is_the_signing_date_not_the_recording_date(self):
        values = _title_prefill({"recording_date": "2020-05-04T00:00:00.000Z"})
        self.assertNotIn("original_loan_date", values)

    def test_an_unreadable_date_is_skipped(self):
        self.assertNotIn("original_loan_date", _title_prefill({"document_date": "sometime in 2020"}))

    def test_placeholder_lenders_are_not_offered(self):
        for placeholder in ("0", "-1", "None", "N/A", "  "):
            with self.subTest(placeholder=placeholder):
                self.assertNotIn("lender", _title_prefill({"lender_name": placeholder}))

    def test_a_rate_the_save_would_reject_is_not_offered(self):
        self.assertNotIn("mortgage_current_rate", _title_prefill({"interest_rate": Decimal("62.5")}))

    def test_zero_amounts_and_terms_are_not_offered(self):
        columns = {"loan_amount": Decimal("0.00"), "estimated_value": Decimal("0"), "term_months": 0}
        self.assertEqual(_title_prefill(columns), {})


class CurrentOwnerTests(SimpleTestCase):
    """Fails closed: the client must be named as a current owner."""

    def test_a_named_current_owner_is_offered_the_values(self):
        self.assertEqual(_fill(_payload())["values"]["lender"], "UMC MORTGAGE")

    def test_the_second_owner_counts_too(self):
        self.assertIsNotNone(_fill(_payload(owners=("JANE GALLAGHER", "DAVID GALLAGHER"))))

    def test_a_client_who_sold_is_offered_nothing(self):
        payload = _payload(
            owners=("JANE BUYER",),
            last_sale={"sellerNames": "David E Gallagher"},
        )
        self.assertIsNone(_fill(payload))

    def test_no_owner_block_is_offered_nothing(self):
        # client_has_sold() says "not sold" here. This must not.
        self.assertIsNone(_fill(_payload(owners=())))

    def test_a_relative_with_the_same_surname_is_not_the_client(self):
        self.assertIsNone(_fill(_payload(owners=("MARY GALLAGHER",))))

    def test_no_payload_is_offered_nothing(self):
        self.assertIsNone(_fill(None))


class WhichLoanTests(SimpleTestCase):
    """Loan fields only when the record says plainly which loan it is."""

    def test_exactly_one_first_mortgage_is_pinned(self):
        fill = _fill(_payload())
        self.assertEqual(
            fill["loan"],
            {"lender": "UMC MORTGAGE", "loan_type": "Va", "signed": "04/27/2020"},
        )
        self.assertEqual(fill["values"]["original_loan_amount"], "254000")

    def test_two_first_mortgages_offer_only_the_home_value(self):
        loans = [_loan(), _loan(lenderName="OTHER BANK", amount=99000)]
        fill = _fill(_payload(loans=loans))
        self.assertIsNone(fill["loan"])
        self.assertEqual(fill["values"], {"home_market_value": "412500"})

    def test_no_entry_marked_first_offers_only_the_home_value(self):
        # select_first_mortgage() would guess the first entry here. Writing
        # into a client's loan needs more than a guess.
        fill = _fill(_payload(loans=[_loan(position="Second")]))
        self.assertIsNone(fill["loan"])
        self.assertEqual(fill["values"], {"home_market_value": "412500"})

    def test_a_credit_line_at_position_first_is_not_the_mortgage(self):
        heloc = _loan(loanType="Credit Line (Revolving)", loanTypeCode="", lenderName="HELOC BANK")
        fill = _fill(_payload(loans=[heloc]))
        self.assertIsNone(fill["loan"])
        self.assertNotIn("lender", fill["values"])

    def test_a_credit_line_next_to_the_first_mortgage_does_not_unpin_it(self):
        heloc = _loan(loanType="Credit Line (Revolving)", loanTypeCode="", lenderName="HELOC BANK")
        pinned = pinned_first_mortgage(_payload(loans=[heloc, _loan()]))
        self.assertEqual(pinned["lenderName"], "UMC MORTGAGE")

    def test_nothing_at_all_is_none(self):
        self.assertIsNone(_fill(_payload(loans=[], estimated_value=None)))


class FreshnessTests(SimpleTestCase):
    def test_a_record_inside_the_window_is_offered(self):
        self.assertIsNotNone(_fill(_payload(), fetched_days_ago=TITLE_FILL_MAX_AGE_DAYS - 1))

    def test_a_record_past_the_window_is_not(self):
        self.assertIsNone(_fill(_payload(), fetched_days_ago=TITLE_FILL_MAX_AGE_DAYS + 1))


class TitleFillPageTests(SignedInRepTestCase):
    """The page and the save, against the real ORM."""

    UID = 9431

    def setUp(self):
        self.sign_in()
        Users.objects.create(
            user_id=self.UID,
            first_name="Title",
            last_name="Fill",
            address="1 Test St",
            zip_code="92101",
            city="San Diego",
            state="CA",
            email="test9431@example.com",
            phone_number="6195550431",
        )
        self.row = FinancialStatus.objects.create(
            user_id=self.UID,
            created_at=datetime.date(2026, 2, 17),
            new_term_with_goodloan=360,
            level=1,
        )

    def _deed(self, **fields):
        base = dict(
            user_id=self.UID,
            address_used="1 Test St, San Diego CA 92101",
            outcome=PropertyRecord.Outcome.HIT,
            payload=_payload(owners=("TITLE FILL",)),
            name_confirmed=True,
            fetched_at=timezone.now(),
        )
        base.update(fields)
        return PropertyRecord.objects.create(**base)

    def _page(self):
        return self.client.get(f"/user/{self.UID}/edit/").content.decode()

    def _save(self, title_filled="", **fields):
        data = {
            "first_name": "Title",
            "last_name": "Fill",
            "zip": "92101",
            "type": "Conventional",
            "title_filled": title_filled,
        }
        data.update(fields)
        response = self.client.post(f"/user/{self.UID}/edit/save/", data)
        self.assertTrue(response.json()["success"], response.json())
        self.row.refresh_from_db()

    def _provenance(self):
        return dict(
            FieldProvenance.objects.filter(user_id=self.UID).values_list("field_key", "source")
        )

    def test_a_confirmed_hit_shows_the_button_and_the_loan(self):
        self._deed()
        html = self._page()
        self.assertIn('id="titleFillButton"', html)
        self.assertIn("1st mortgage with UMC MORTGAGE, signed 04/27/2020", html)
        data = re.search(r'<script id="title-prefill-data" type="application/json">(.*?)</script>', html)
        self.assertEqual(json.loads(data.group(1))["original_loan_amount"], "254000")

    def _assert_disabled(self, html, reason):
        self.assertIn('id="titleFillButton"', html)
        self.assertRegex(html, r'id="titleFillButton"[^>]*\bdisabled\b')
        self.assertIn(reason, html)
        self.assertNotIn('id="title-prefill-data"', html)

    def test_an_available_fill_leaves_the_button_enabled(self):
        self._deed()
        self.assertNotRegex(self._page(), r'id="titleFillButton"[^>]*\bdisabled\b')

    def test_no_deed_record_disables_the_button_with_the_reason(self):
        self._assert_disabled(self._page(), "No title record has been pulled for this client yet.")

    def test_an_address_not_found_disables_the_button_with_the_reason(self):
        self._deed(outcome=PropertyRecord.Outcome.NOT_FOUND, payload=None)
        self._assert_disabled(self._page(), "found no record for this client&#x27;s address")

    def test_an_unconfirmed_owner_name_disables_the_button_with_the_reason(self):
        # Unconfirmed AND still a mismatch under today's matcher. A stored
        # False whose names do match is re-confirmed; see the test below.
        self._deed(
            name_confirmed=False,
            payload=_payload(owners=("SOMEONE ELSE",), last_sale={"buyerNames": "SOMEONE ELSE"}),
        )
        self._assert_disabled(self._page(), "don&#x27;t match this client")

    def test_a_record_stored_unconfirmed_is_rechecked_with_todays_matcher(self):
        # Stored before the matcher handled compound surnames: the client is
        # "Title Fill", the deed says "TITLE FI LL".
        self._deed(name_confirmed=False, payload=_payload(owners=("TITLE FI LL",)))
        self.assertNotRegex(self._page(), r'id="titleFillButton"[^>]*\bdisabled\b')

    def test_a_stale_record_disables_the_button_with_the_reason(self):
        self._deed(fetched_at=timezone.now() - datetime.timedelta(days=TITLE_FILL_MAX_AGE_DAYS + 1))
        self._assert_disabled(self._page(), f"more than {TITLE_FILL_MAX_AGE_DAYS} days ago")

    def test_a_non_owner_disables_the_button_and_names_the_title_owners(self):
        self._deed(payload=_payload(owners=("FILL FAMILY TRUST",)))
        self._assert_disabled(self._page(), "title owners: FILL FAMILY TRUST")

    def test_no_financial_record_disables_the_button_with_the_reason(self):
        self.row.delete()
        self._deed()
        self._assert_disabled(self._page(), "no financial record to fill yet")

    def test_title_filled_values_save_and_are_recorded_as_title_sourced(self):
        self._deed()
        self._save(
            title_filled="lender,original_loan_amount,original_loan_date,home_market_value",
            lender="UMC MORTGAGE",
            original_loan_amount="254000",
            original_loan_date="04/27/2020",
            home_market_value="412500",
        )
        self.assertEqual(self.row.lender, "UMC MORTGAGE")
        self.assertEqual(self.row.original_loan_date, "20200427")
        self.assertEqual(
            self._provenance(),
            {
                "lender": "record",
                "originalLoanAmount": "record",
                "originalLoanDate": "record",
                "homeMarketValue": "record",
            },
        )
        row = FieldProvenance.objects.get(user_id=self.UID, field_key="lender")
        self.assertEqual(row.financial_status_id, self.row.pk)

    def test_a_title_home_value_does_not_outrank_pre_fi(self):
        # A hand-typed home value is stamped manual and beats the AVM. The
        # title's figure is a vendor estimate and must not.
        self._deed()
        self._save(title_filled="home_market_value", home_market_value="412500")
        self.assertNotEqual(self.row.home_market_value_source, MANUAL_SOURCE)

    def test_a_claimed_field_whose_value_was_changed_is_not_recorded(self):
        # The browser's list is only a claim; the server checks the value.
        self._deed()
        self._save(title_filled="lender", lender="SOMEONE ELSE")
        self.assertEqual(self._provenance(), {})

    def test_a_claim_without_a_title_record_is_not_recorded(self):
        self._save(title_filled="lender", lender="UMC MORTGAGE")
        self.assertEqual(self._provenance(), {})

    def test_a_later_hand_edit_removes_the_title_source(self):
        self._deed()
        self._save(title_filled="lender", lender="UMC MORTGAGE")
        self._save(lender="REP TYPED LENDER")
        self.assertNotIn("lender", self._provenance())

    def test_resaving_unchanged_keeps_the_title_source(self):
        self._deed()
        self._save(title_filled="lender", lender="UMC MORTGAGE")
        self._save(lender="UMC MORTGAGE")
        self.assertEqual(self._provenance(), {"lender": "record"})
