"""Title cross-validation capture, create-time auto-fill and Quick create.

Three pieces (feat/reapi-capture-quick-create):

1. Capture. Every PropertyDetail field a credit-vs-title cross-check needs is
   stored as a PropertyRecord column or a PropertyLien row, at every store,
   and backfillable from stored payloads with no vendor call.
2. Auto-fill. A client created by hand gets one budgeted title pull right
   after creation, and blank fields only are filled from it under the Edit
   page's guards, with FieldProvenance source=record. Never a balance, a rate
   or a term.
3. Quick create -- replaced by Quick Register (Epic 1) before release; see
   test_quick_register.py.

No test calls a vendor: fetch_property_detail_api and prefi_client.prequalify
are patched everywhere they could be reached. Payloads are the scrubbed
fixtures under sales_app/tests/fixtures/.
"""

import copy
import datetime
import json
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from sales_app import provenance
from sales_app.completeness import autofill
from sales_app.completeness.crossval import (
    CROSSVAL_COLUMNS,
    CROSSVAL_VERSION,
    extract_crossval,
    extract_liens,
)
from sales_app.completeness.store import refresh_crossval, store_property_record
from sales_app.completeness.title_facts import title_facts
from sales_app.models import (
    ApiCallLedger,
    FieldProvenance,
    FinancialStatus,
    PropertyLien,
    PropertyRecord,
    Users,
)
from sales_app.tests.test_user_edit_row_selection import SignedInRepTestCase

FIXTURES = Path(__file__).parent / "fixtures"


def _load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


HIT = _load("property_detail_hit.json")
HELOC = _load("property_detail_heloc.json")
NOT_FOUND = _load("property_detail_not_found.json")

# The hit fixture's owners are QUINN A SAMPLE and RILEY C SAMPLE.
FIRST, LAST = "Quinn", "Sample"


def _hit(**data_overrides):
    payload = copy.deepcopy(HIT)
    payload["data"].update(data_overrides)
    return payload


# --------------------------------------------------------------------------- #
# 1. Capture
# --------------------------------------------------------------------------- #
class ExtractCrossvalTests(SimpleTestCase):
    def test_every_column_is_returned_even_for_a_miss(self):
        values = extract_crossval(NOT_FOUND)
        self.assertEqual(set(values), set(CROSSVAL_COLUMNS))
        self.assertEqual(values["crossval_version"], CROSSVAL_VERSION)
        self.assertTrue(
            all(v is None for k, v in values.items() if k != "crossval_version")
        )

    def test_value_and_tax_fields(self):
        values = extract_crossval(HIT)
        self.assertEqual(values["tax_amount"], Decimal("10034.04"))
        self.assertEqual(values["tax_year"], 2025)
        self.assertEqual(values["assessed_value"], Decimal("649000"))
        self.assertEqual(
            values["assessment_year"], HIT["data"]["taxInfo"]["assessmentYear"]
        )
        # The vendor's 0 is its "unknown", not a $0 market value.
        self.assertIsNone(values["market_value"])

    def test_last_sale_owners_and_property(self):
        values = extract_crossval(HIT)
        self.assertEqual(values["last_sale_price"], Decimal("715000"))
        self.assertEqual(values["last_sale_date"], datetime.date(2025, 11, 25))
        self.assertEqual(values["last_sale_document_type"], "Grant Deed")
        self.assertIs(values["last_sale_arms_length"], True)
        self.assertEqual(values["owner1_name"], "QUINN A SAMPLE")
        self.assertEqual(values["owner2_name"], "RILEY C SAMPLE")
        self.assertEqual(values["property_type"], "CONDO")
        self.assertEqual(values["vendor_last_update"], datetime.date(2026, 8, 12))

    def test_lien_summary(self):
        values = extract_crossval(HIT)
        self.assertEqual(values["open_lien_count"], 1)
        self.assertEqual(values["open_mortgage_count"], 1)
        self.assertEqual(values["open_heloc_count"], 0)
        self.assertIsNone(values["open_heloc_line_total"])
        self.assertEqual(values["open_second_lien_count"], 0)
        self.assertIs(values["first_lien_is_va"], True)
        self.assertIs(values["any_open_va_lien"], True)
        self.assertEqual(
            values["latest_lien_recording_date"], datetime.date(2025, 11, 25)
        )
        self.assertIs(values["free_and_clear"], False)

    def test_an_open_credit_line_is_counted_as_a_line_not_a_balance(self):
        values = extract_crossval(HELOC)
        self.assertGreaterEqual(values["open_heloc_count"], 1)
        self.assertIsNotNone(values["open_heloc_line_total"])

    def test_foreclosure_history(self):
        values = extract_crossval(HIT)
        self.assertEqual(values["foreclosure_event_count"], 1)
        self.assertEqual(values["latest_foreclosure_document"], "Notice of Default")
        self.assertEqual(values["latest_foreclosure_date"], datetime.date(2008, 4, 25))
        self.assertEqual(values["foreclosure_notice_type"], "NOD")
        self.assertIs(values["lis_pendens"], False)

    def test_a_lis_pendens_filing_is_flagged(self):
        filing = {
            "documentType": "LisPendens",
            "noticeType": "NOL",
            "recordingDate": "2024-01-02",
        }
        self.assertIs(
            extract_crossval(_hit(foreclosureInfo=[filing]))["lis_pendens"], True
        )

    def test_the_vendor_mortgage_balance_is_never_captured(self):
        balance = HIT["data"]["estimatedMortgageBalance"]
        values = extract_crossval(HIT)
        self.assertNotIn(
            Decimal(str(balance)),
            [v for v in values.values() if isinstance(v, Decimal)],
        )
        names = {f.name for f in PropertyRecord._meta.get_fields()}
        self.assertFalse({n for n in names if "balance" in n})

    def test_every_lien_open_and_closed_becomes_a_row(self):
        rows = extract_liens(HIT)
        self.assertEqual(len(rows), len(HIT["data"]["mortgageHistory"]))
        open_rows = [r for r in rows if r["is_open"]]
        self.assertEqual(len(open_rows), 1)
        self.assertEqual(open_rows[0]["kind"], "VA")
        self.assertEqual(open_rows[0]["amount"], Decimal("429000"))
        self.assertEqual(open_rows[0]["document_date"], datetime.date(2025, 11, 25))
        lines = [r for r in rows if r["is_credit_line"]]
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(not r["is_second_lien"] for r in lines))


class StoreCrossvalTests(TestCase):
    UID = 870001

    def _user(self):
        return Users(
            user_id=self.UID,
            first_name=FIRST,
            last_name=LAST,
            address="1 EXAMPLE ST",
            city="SAN DIEGO",
            state="CA",
            zip_code="92101",
        )

    def test_store_writes_columns_and_liens(self):
        record = store_property_record(self._user(), HIT)
        record.refresh_from_db()
        self.assertEqual(record.tax_amount, Decimal("10034.04"))
        self.assertEqual(record.crossval_version, CROSSVAL_VERSION)
        self.assertEqual(record.liens.count(), len(HIT["data"]["mortgageHistory"]))
        self.assertTrue(record.liens.filter(is_open=True, kind="VA").exists())

    def test_a_re_store_replaces_liens_rather_than_duplicating(self):
        store_property_record(self._user(), HIT)
        store_property_record(self._user(), HIT)
        self.assertEqual(
            PropertyLien.objects.filter(user_id=self.UID).count(),
            len(HIT["data"]["mortgageHistory"]),
        )

    def test_an_error_keeps_the_previous_capture(self):
        store_property_record(self._user(), HIT)
        store_property_record(self._user(), None)
        record = PropertyRecord.objects.get(user_id=self.UID)
        self.assertEqual(record.outcome, PropertyRecord.Outcome.ERROR)
        self.assertEqual(record.tax_amount, Decimal("10034.04"))
        self.assertTrue(record.liens.exists())

    def test_a_not_found_clears_the_capture(self):
        store_property_record(self._user(), HIT)
        store_property_record(self._user(), NOT_FOUND)
        record = PropertyRecord.objects.get(user_id=self.UID)
        self.assertIsNone(record.tax_amount)
        self.assertFalse(record.liens.exists())

    def test_deleting_the_record_deletes_its_liens(self):
        store_property_record(self._user(), HIT)
        PropertyRecord.objects.filter(user_id=self.UID).delete()
        self.assertFalse(PropertyLien.objects.filter(user_id=self.UID).exists())

    def test_refresh_rebuilds_from_the_stored_payload(self):
        record = store_property_record(self._user(), HIT)
        PropertyRecord.objects.filter(pk=record.pk).update(
            tax_amount=None, crossval_version=None
        )
        PropertyLien.objects.filter(record=record).delete()
        record.refresh_from_db()
        self.assertTrue(refresh_crossval(record))
        record.refresh_from_db()
        self.assertEqual(record.tax_amount, Decimal("10034.04"))
        self.assertTrue(record.liens.exists())

    def test_backfill_command_spends_no_vendor_call(self):
        record = store_property_record(self._user(), HIT)
        PropertyRecord.objects.filter(pk=record.pk).update(
            crossval_version=None, tax_amount=None
        )
        out = StringIO()
        with patch(
            "sales_app.completeness.store.fetch_property_detail_api",
            side_effect=AssertionError("vendor called"),
        ):
            call_command("backfill_property_crossval", "--dry-run", stdout=out)
            self.assertIn("1 property record(s) would be re-extracted", out.getvalue())
            call_command("backfill_property_crossval", stdout=out)
        record.refresh_from_db()
        self.assertEqual(record.tax_amount, Decimal("10034.04"))
        self.assertEqual(record.crossval_version, CROSSVAL_VERSION)

    def test_title_facts_exposes_columns_and_liens_without_rates(self):
        store_property_record(self._user(), HIT)
        facts = title_facts(self.UID)
        self.assertTrue(facts["usable"])
        self.assertEqual(facts["columns"]["tax_amount"], Decimal("10034.04"))
        self.assertTrue(any(l["is_open"] for l in facts["liens"]))
        self.assertNotIn("interest_rate", facts["liens"][0])
        self.assertIsNone(title_facts(999999999))


# --------------------------------------------------------------------------- #
# 2. Auto-fill
# --------------------------------------------------------------------------- #
class AutofillTests(TestCase):
    UID = 870101

    def setUp(self):
        self.user = Users.objects.create(
            user_id=self.UID,
            first_name=FIRST,
            last_name=LAST,
            address="1 EXAMPLE ST",
            city="SAN DIEGO",
            state="CA",
            zip_code="92101",
        )
        self.fs = FinancialStatus.objects.create(
            user_id=self.UID,
            created_at=datetime.date(2026, 10, 1),
            level=6,
            new_term_with_goodloan=360,
        )

    def _store(self, payload, days_ago=1):
        record = store_property_record(self.user, payload)
        fetched = timezone.now() - datetime.timedelta(days=days_ago)
        PropertyRecord.objects.filter(pk=record.pk).update(fetched_at=fetched)
        return fetched

    def test_blanks_are_filled_in_the_save_formats(self):
        self._store(HIT)
        result = autofill.autofill_from_title(self.user)
        self.fs.refresh_from_db()
        self.assertEqual(self.fs.home_market_value, Decimal("699000"))
        self.assertEqual(self.fs.property_taxes, Decimal("10034.04"))
        self.assertEqual(self.fs.purchase_price, Decimal("715000"))
        self.assertEqual(self.fs.purchase_date, "25/11/2025")  # the column's DD/MM/YYYY
        self.assertEqual(self.fs.original_loan_amount, Decimal("429000"))
        self.assertEqual(self.fs.original_loan_date, "20251125")
        self.assertEqual(self.fs.va_loan_date, "20251125")
        self.assertEqual(self.fs.lender, "Rocket Mortgage Llc")
        self.assertEqual(result.count, 8)
        # Home value from the title is a vendor estimate, never a "manual" entry.
        self.assertIsNone(self.fs.home_market_value_source)

    def test_provenance_is_record_stamped_with_the_fetch_time(self):
        fetched = self._store(HIT)
        autofill.autofill_from_title(self.user)
        # The title's co-owner also lands in Spouse Name (spouse_sync, its own
        # provenance); only this module's rows are checked here.
        rows = FieldProvenance.objects.filter(
            user_id=self.UID, note=autofill.AUTOFILL_NOTE
        )
        self.assertEqual(
            set(rows.values_list("field_key", flat=True)),
            set(autofill.AUTOFILL_FIELDS.values()),
        )
        for row in rows:
            self.assertEqual(row.source, provenance.RECORD.key)
            self.assertEqual(row.note, autofill.AUTOFILL_NOTE)
            self.assertEqual(row.financial_status_id, self.fs.pk)
            self.assertLess(abs((row.recorded_at - fetched).total_seconds()), 1)

    def test_a_typed_value_is_never_overwritten(self):
        FinancialStatus.objects.filter(pk=self.fs.pk).update(
            home_market_value=Decimal("500000"), lender="TYPED LENDER"
        )
        self._store(HIT)
        result = autofill.autofill_from_title(self.user)
        self.fs.refresh_from_db()
        self.assertEqual(self.fs.home_market_value, Decimal("500000"))
        self.assertEqual(self.fs.lender, "TYPED LENDER")
        self.assertNotIn("home_market_value", result.filled)
        self.assertFalse(
            FieldProvenance.objects.filter(
                user_id=self.UID, field_key="homeMarketValue"
            ).exists()
        )

    def test_rate_term_and_balances_are_never_filled(self):
        loan = HIT["data"]["currentMortgages"][0]
        payload = _hit(
            currentMortgages=[dict(loan, interestRate=6.375, term="360")],
            mortgageHistory=[
                dict(HIT["data"]["mortgageHistory"][0], interestRate=6.375, term="360")
            ],
        )
        self._store(payload)
        autofill.autofill_from_title(self.user)
        self.fs.refresh_from_db()
        for column in autofill.NEVER_FILLED:
            self.assertNotIn(column, autofill.AUTOFILL_FIELDS)
        self.assertIsNone(self.fs.mortgage_current_rate)
        self.assertIsNone(self.fs.mortgage_term_length)
        self.assertIsNone(self.fs.mortgage_overall_balance)
        self.assertIsNone(self.fs.heloc_balance)

    def test_a_name_mismatch_fills_nothing(self):
        self._store(HIT)
        self.user.first_name, self.user.last_name = "Someone", "Else"
        result = autofill.autofill_from_title(self.user)
        self.assertEqual(result.count, 0)
        self.assertTrue(result.skipped_reason)
        self.assertFalse(
            FieldProvenance.objects.filter(
                user_id=self.UID, note=autofill.AUTOFILL_NOTE
            ).exists()
        )

    def test_a_record_older_than_180_days_fills_nothing(self):
        self._store(HIT, days_ago=181)
        result = autofill.autofill_from_title(self.user)
        self.assertEqual(result.count, 0)
        self.assertIn("more than 180 days", result.skipped_reason)

    def test_a_client_named_only_as_buyer_is_not_a_current_owner(self):
        payload = _hit(ownerInfo={"owner1FullName": "NEW OWNER LLC"})
        self._store(payload)
        result = autofill.autofill_from_title(self.user)
        self.assertEqual(result.count, 0)

    def test_two_first_liens_fill_only_property_fields(self):
        loan = HIT["data"]["currentMortgages"][0]
        self._store(_hit(currentMortgages=[loan, dict(loan, mortgageId="2")]))
        result = autofill.autofill_from_title(self.user)
        self.assertIn("home_market_value", result.filled)
        for column in (
            "original_loan_amount",
            "original_loan_date",
            "lender",
            "va_loan_date",
        ):
            self.assertNotIn(column, result.filled)

    def test_a_non_arms_length_conveyance_is_not_a_purchase(self):
        sale = dict(
            HIT["data"]["lastSale"],
            armsLength=False,
            documentType="Intrafamily Transfer",
        )
        self._store(_hit(lastSale=sale))
        result = autofill.autofill_from_title(self.user)
        self.assertNotIn("purchase_price", result.filled)
        self.assertNotIn("purchase_date", result.filled)

    def test_a_second_run_changes_nothing(self):
        self._store(HIT)
        autofill.autofill_from_title(self.user)
        self.assertEqual(autofill.autofill_from_title(self.user).count, 0)

    def test_a_later_hand_edit_drops_the_record_dot(self):
        self._store(HIT)
        autofill.autofill_from_title(self.user)
        self.fs.refresh_from_db()
        before = autofill.snapshot(self.fs)
        self.fs.property_taxes = Decimal("9000")
        self.fs.save(update_fields=["property_taxes"])
        autofill.forget_changed(self.user, self.fs, before)
        keys = set(
            FieldProvenance.objects.filter(user_id=self.UID).values_list(
                "field_key", flat=True
            )
        )
        self.assertNotIn("propertyTaxes", keys)
        self.assertIn("homeMarketValue", keys)


class CreateTimeFetchTests(SignedInRepTestCase):
    """save_new_client_view and add_new_client_view pull the title once."""

    def setUp(self):
        self.sign_in()

    def _post(self, **extra):
        data = {
            "first_name": FIRST,
            "last_name": LAST,
            "address": "1 EXAMPLE ST",
            "city": "SAN DIEGO",
            "state": "CA",
            "zip": "92101",
            "email": "quinn.sample@example.com",
            "phone": "6195550111",
            # The page posts this read-only field; financial_metrics needs it.
            "created_date": "10/19/2026",
            "new_term_with_goodloan": "360",
        }
        data.update(extra)
        return self.client.post(reverse("save_new_client"), data)

    def test_a_new_client_is_pulled_once_and_filled(self):
        with patch(
            "sales_app.completeness.store.fetch_property_detail_api", return_value=HIT
        ) as fetch:
            resp = self._post(home_market_value="550000")
        self.assertTrue(resp.json()["success"], resp.json())
        user_id = resp.json()["user_id"]
        fetch.assert_called_once()
        self.assertEqual(
            fetch.call_args.kwargs["caller"], ApiCallLedger.Caller.CLIENT_CREATE
        )
        fs = FinancialStatus.objects.get(user_id=user_id)
        self.assertEqual(fs.home_market_value, Decimal("550000"))  # typed: kept
        self.assertEqual(fs.property_taxes, Decimal("10034.04"))  # blank: filled

        # Opening the profile next does not pay for the same record again.
        with patch(
            "sales_app.completeness.store.fetch_property_detail_api"
        ) as fetch_again:
            self.client.get(reverse("user_detail", args=[user_id]))
        fetch_again.assert_not_called()

    def test_no_address_means_no_call(self):
        with patch("sales_app.completeness.store.fetch_property_detail_api") as fetch:
            resp = self._post(address="", first_name="Nadia", last_name="Noaddress")
        self.assertTrue(resp.json()["success"])
        fetch.assert_not_called()

    def test_an_exhausted_allowance_means_no_call(self):
        with patch(
            "sales_app.completeness.budget.remaining_for_live", return_value=0
        ), patch("sales_app.completeness.store.fetch_property_detail_api") as fetch:
            resp = self._post()
        self.assertTrue(resp.json()["success"])
        fetch.assert_not_called()

    def test_a_vendor_failure_never_undoes_the_create(self):
        with patch(
            "sales_app.completeness.store.fetch_property_detail_api",
            side_effect=RuntimeError("down"),
        ):
            resp = self._post()
        self.assertTrue(resp.json()["success"])
        self.assertTrue(Users.objects.filter(pk=resp.json()["user_id"]).exists())


# 3. Quick create was replaced by Quick Register before release; its tests
#    live in test_quick_register.py.
