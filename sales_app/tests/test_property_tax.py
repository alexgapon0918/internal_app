"""EXSTNGIMPL-312 -- the county tax figure, and refusing to invent a forecast.

The fixtures here are the real recorded PropertyDetail payloads already in
sales_app/tests/fixtures/, so every taxInfo path asserted below is one the
vendor genuinely sends. property_detail_no_mortgage.json earns its place
twice over: its taxAmount is null AND its taxInfo.year (2024) differs from
its assessmentYear (2025), which is the case that makes "just use the current
year" wrong.

The most important tests in this module are the ones that assert we show
NOTHING: no increase from a single reading, no figure without a year, no
trend from two readings of the same tax year. The ticket asks for a forecast
the data cannot support, and these pin the refusal so a later change cannot
quietly start guessing.
"""

import json
import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import (
    FinancialStatus,
    PropertyRecord,
    PropertyTaxReading,
    Users,
)
from sales_app.property_tax import (
    extract_tax,
    monthly,
    read_tax_info,
    record_reading,
    tax_for_client,
    tax_increase,
    tax_snapshot,
)

FIXTURES = Path(__file__).parent / "fixtures"
PARTIALS = Path(__file__).resolve().parents[2] / "templates" / "partials"


def _fixture(name):
    return json.loads((FIXTURES / name).read_text())


HIT = _fixture("property_detail_hit.json")
HELOC = _fixture("property_detail_heloc.json")
NO_MORTGAGE = _fixture("property_detail_no_mortgage.json")
NOT_FOUND = _fixture("property_detail_not_found.json")


class Reading:
    """A stand-in for a PropertyTaxReading row, for the pure calculations."""

    def __init__(self, tax_year, annual_amount):
        self.tax_year = tax_year
        self.annual_amount = annual_amount


class ReadingTheVendorPayloadTests(SimpleTestCase):
    def test_the_recorded_payload_carries_tax_info(self):
        info = read_tax_info(HIT)
        self.assertEqual(info["taxAmount"], "10034.04")
        self.assertEqual(info["year"], 2025)
        self.assertEqual(info["assessedValue"], 649000)

    def test_a_payload_without_tax_info_is_not_an_error(self):
        self.assertIsNone(read_tax_info(NOT_FOUND))

    def test_vendor_junk_never_raises(self):
        for junk in (
            None,
            "",
            [],
            0,
            {"data": None},
            {"data": []},
            {"data": {"taxInfo": "x"}},
        ):
            with self.subTest(junk=junk):
                self.assertIsNone(read_tax_info(junk))

    def test_every_declared_field_is_always_returned(self):
        """A caller must never mistake 'never attempted' for 'vendor had
        nothing' -- the contract extract_deed() keeps."""
        result = extract_tax(NOT_FOUND)
        self.assertEqual(
            set(result),
            {
                "annual_amount",
                "tax_year",
                "assessed_value",
                "assessment_year",
                "market_value",
                "delinquent_year",
            },
        )
        self.assertTrue(all(v is None for v in result.values()))

    def test_the_amount_arrives_as_a_string_and_becomes_a_decimal(self):
        """taxAmount is quoted in every recorded payload; the year is not."""
        result = extract_tax(HIT)
        self.assertEqual(result["annual_amount"], Decimal("10034.04"))
        self.assertIsInstance(result["annual_amount"], Decimal)
        self.assertEqual(result["tax_year"], 2025)

    def test_the_tax_year_is_not_the_assessment_year(self):
        """Recorded fact, not a hypothetical: this payload's bill is for 2024
        while the assessment behind it is 2025. Reading one for the other
        would misdate the figure by a year."""
        result = extract_tax(NO_MORTGAGE)
        self.assertEqual(result["tax_year"], 2024)
        self.assertEqual(result["assessment_year"], 2025)

    def test_a_nonsense_year_is_rejected_rather_than_stored(self):
        """A year of 0 has been seen on empty parcels. Stored, it sorts as the
        oldest reading forever and silently wins every trend comparison."""
        for bad in (0, "", None, "abc", 1800, 3000):
            with self.subTest(bad=bad):
                payload = {"data": {"taxInfo": {"taxAmount": "100", "year": bad}}}
                self.assertIsNone(extract_tax(payload)["tax_year"])


class TheMonthlyShareTests(SimpleTestCase):
    def test_the_annual_bill_divides_into_twelve(self):
        self.assertEqual(monthly(Decimal("10034.04")), Decimal("836.17"))

    def test_rounding_is_half_up_not_bankers(self):
        """Shown beside an annual figure the reader can divide themselves."""
        self.assertEqual(monthly(Decimal("6.06")), Decimal("0.51"))

    def test_nothing_divides_into_nothing(self):
        self.assertIsNone(monthly(None))
        self.assertIsNone(monthly(""))


class TheSnapshotTests(SimpleTestCase):
    def test_a_recorded_payload_produces_a_usable_snapshot(self):
        snap = tax_snapshot(HIT)
        self.assertTrue(snap.available)
        self.assertEqual(snap.annual_amount, Decimal("10034.04"))
        self.assertEqual(snap.monthly_amount, Decimal("836.17"))
        self.assertEqual(snap.tax_year, 2025)

    def test_a_missing_amount_is_not_available(self):
        """property_detail_no_mortgage.json really has taxAmount: null."""
        self.assertIsNone(read_tax_info(NO_MORTGAGE)["taxAmount"])
        self.assertFalse(tax_snapshot(NO_MORTGAGE).available)

    def test_an_amount_without_a_year_is_not_available(self):
        """The whole reason `available` tests two things. Readings on file run
        2019-2026, so an undated figure would be shown as this year's bill."""
        payload = {"data": {"taxInfo": {"taxAmount": "4200.00"}}}
        snap = tax_snapshot(payload)
        self.assertEqual(snap.annual_amount, Decimal("4200.00"))
        self.assertIsNone(snap.tax_year)
        self.assertFalse(snap.available)

    def test_a_zero_bill_is_a_fact_and_a_negative_one_is_junk(self):
        zero = tax_snapshot({"data": {"taxInfo": {"taxAmount": "0", "year": 2025}}})
        self.assertTrue(zero.available)
        self.assertEqual(zero.annual_amount, Decimal("0"))

        negative = tax_snapshot(
            {"data": {"taxInfo": {"taxAmount": "-500", "year": 2025}}}
        )
        self.assertFalse(negative.available)

    def test_an_empty_snapshot_answers_rather_than_raising(self):
        snap = tax_snapshot(None)
        self.assertFalse(snap.available)
        self.assertIsNone(snap.annual_amount)

    def test_the_second_recorded_property_also_resolves(self):
        snap = tax_snapshot(HELOC)
        self.assertEqual(snap.annual_amount, Decimal("6129.20"))
        self.assertEqual(snap.tax_year, 2025)


class TheIncreaseCalculationTests(SimpleTestCase):
    """The part the ticket is really about, and the part with no data yet."""

    def test_one_reading_is_not_a_trend(self):
        """THE ANSWER FOR EVERY CLIENT TODAY. None, never zero: 'we do not
        know' and 'it did not change' are different claims and only one of
        them is true."""
        self.assertIsNone(tax_increase([Reading(2025, Decimal("10034.04"))]))

    def test_no_readings_is_not_a_trend(self):
        self.assertIsNone(tax_increase([]))
        self.assertIsNone(tax_increase(None))

    def test_two_readings_of_the_same_year_are_one_fact_seen_twice(self):
        """The defect that made financial_status unusable for this: ~3,271
        clients have several rows, and a third of the pairs show tax FALLING,
        which county bills do not do. Re-import noise, not a trend."""
        self.assertIsNone(
            tax_increase(
                [
                    Reading(2025, Decimal("10034.04")),
                    Reading(2025, Decimal("9000.00")),
                ]
            )
        )

    def test_two_years_produce_the_increase(self):
        change = tax_increase(
            [
                Reading(2024, Decimal("8400.00")),
                Reading(2025, Decimal("12000.00")),
            ]
        )
        self.assertEqual(change.annual_change, Decimal("3600.00"))
        self.assertEqual(change.monthly_change, Decimal("300.00"))
        self.assertEqual(change.from_year, 2024)
        self.assertEqual(change.to_year, 2025)
        self.assertTrue(change.rose)

    def test_the_two_most_recent_years_are_compared_not_the_extremes(self):
        """A client with a long history is told what just happened, not what
        happened since 2019."""
        change = tax_increase(
            [
                Reading(2019, Decimal("1000.00")),
                Reading(2024, Decimal("8400.00")),
                Reading(2025, Decimal("9000.00")),
            ]
        )
        self.assertEqual((change.from_year, change.to_year), (2024, 2025))
        self.assertEqual(change.annual_change, Decimal("600.00"))

    def test_readings_out_of_order_still_compare_correctly(self):
        change = tax_increase(
            [
                Reading(2025, Decimal("9000.00")),
                Reading(2024, Decimal("8400.00")),
            ]
        )
        self.assertEqual((change.from_year, change.to_year), (2024, 2025))

    def test_a_fall_is_reported_as_a_fall_not_suppressed(self):
        """Rare but real -- a successful assessment appeal. Reporting it as no
        change would be the same dishonesty as inventing a rise."""
        change = tax_increase(
            [
                Reading(2024, Decimal("9000.00")),
                Reading(2025, Decimal("8400.00")),
            ]
        )
        self.assertEqual(change.annual_change, Decimal("-600.00"))
        self.assertFalse(change.rose)

    def test_an_undated_or_unpriced_reading_is_ignored_not_guessed(self):
        self.assertIsNone(
            tax_increase(
                [
                    Reading(2024, Decimal("8400.00")),
                    Reading(None, Decimal("9000.00")),
                ]
            )
        )
        self.assertIsNone(
            tax_increase(
                [
                    Reading(2024, Decimal("8400.00")),
                    Reading(2025, None),
                ]
            )
        )

    def test_there_is_no_forecast_field_to_render(self):
        """The ticket asks for 'another increase is expected', its timing and
        its amount. Nothing we hold carries a reassessment schedule, so the
        key is ABSENT rather than stubbed -- a stub is what downstream code
        starts rendering as a fact."""
        change = tax_increase(
            [
                Reading(2024, Decimal("8400.00")),
                Reading(2025, Decimal("9000.00")),
            ]
        )
        for invented in (
            "forecast",
            "next_increase",
            "expected_amount",
            "months_until",
        ):
            self.assertFalse(hasattr(change, invented), invented)


#: record_reading takes the PropertyRecord, not (user_id, payload), so the
#: outcome and name_confirmed gates cannot be applied on one call path and
#: forgotten on the other (review of #405). It SAVES the record, one row
#: per client overwritten in place, because that is what production does
#: and because tax_for_client resolves the client's current address from
#: it -- readings are scoped to one house.
TEST_ADDRESS = "1 MAIN ST, AURORA CO 80016"


def _rec(
    user_id,
    payload,
    *,
    outcome=PropertyRecord.Outcome.HIT,
    name_confirmed=True,
    address_used=TEST_ADDRESS,
):
    record, _ = PropertyRecord.objects.update_or_create(
        user_id=user_id,
        defaults={
            "payload": payload,
            "outcome": outcome,
            "name_confirmed": name_confirmed,
            "address_used": address_used,
        },
    )
    return record


@override_settings(SECURE_SSL_REDIRECT=False)
class RecordingReadingsTests(TestCase):
    databases = ["default", "for_auth"]

    def test_a_payload_becomes_one_reading(self):
        reading = record_reading(_rec(555001, HIT))
        self.assertEqual(reading.tax_year, 2025)
        self.assertEqual(reading.annual_amount, Decimal("10034.04"))
        self.assertEqual(reading.assessed_value, Decimal("649000"))
        self.assertEqual(PropertyTaxReading.objects.filter(user_id=555001).count(), 1)

    def test_reading_the_same_client_again_does_not_add_a_data_point(self):
        """The design's whole point. A rep opening a property page fifty times
        must record ONE reading, or the 'trend' measures how often a client
        got looked at."""
        for _ in range(5):
            record_reading(_rec(555002, HIT))
        self.assertEqual(PropertyTaxReading.objects.filter(user_id=555002).count(), 1)
        self.assertIsNone(tax_for_client(555002)["increase"])

    def test_a_new_assessment_year_does_add_one(self):
        record_reading(_rec(555003, HIT))
        later = json.loads(json.dumps(HIT))
        later["data"]["taxInfo"]["year"] = 2026
        later["data"]["taxInfo"]["taxAmount"] = "13634.04"
        record_reading(_rec(555003, later))

        self.assertEqual(PropertyTaxReading.objects.filter(user_id=555003).count(), 2)
        change = tax_for_client(555003)["increase"]
        self.assertEqual(change.annual_change, Decimal("3600.00"))
        self.assertEqual(change.monthly_change, Decimal("300.00"))
        self.assertEqual((change.from_year, change.to_year), (2025, 2026))

    def test_a_corrected_figure_for_the_same_year_overwrites(self):
        record_reading(_rec(555004, HIT))
        corrected = json.loads(json.dumps(HIT))
        corrected["data"]["taxInfo"]["taxAmount"] = "10500.00"
        record_reading(_rec(555004, corrected))

        rows = PropertyTaxReading.objects.filter(user_id=555004)
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.first().annual_amount, Decimal("10500.00"))

    def test_a_payload_with_nothing_to_record_records_nothing(self):
        self.assertIsNone(record_reading(_rec(555005, NO_MORTGAGE)))
        self.assertIsNone(record_reading(_rec(555005, NOT_FOUND)))
        self.assertIsNone(record_reading(_rec(555005, None)))
        self.assertFalse(PropertyTaxReading.objects.filter(user_id=555005).exists())

    def test_clients_do_not_share_readings(self):
        record_reading(_rec(555006, HIT))
        record_reading(_rec(555007, HELOC))
        self.assertEqual(
            tax_for_client(555006)["snapshot"].annual_amount, Decimal("10034.04")
        )
        self.assertEqual(
            tax_for_client(555007)["snapshot"].annual_amount, Decimal("6129.20")
        )

    def test_a_client_with_no_readings_gets_an_empty_answer_not_an_error(self):
        result = tax_for_client(555099)
        self.assertFalse(result["snapshot"].available)
        self.assertIsNone(result["increase"])


@override_settings(SECURE_SSL_REDIRECT=False)
class WhatWeRefuseToRecordTests(TestCase):
    """The gates added in the review of #405.

    A reading is a claim that *this* client's house was assessed at *this*
    figure. Each case below is one where we cannot support that claim. The
    row is worse than no row: a reading saved without the address cannot be
    repaired afterwards, because there is nothing left to repair it from --
    PropertyRecord holds one row per client and overwrites it.
    """

    databases = ["default", "for_auth"]

    OTHER_HOUSE = "9 OAK AVE, DENVER CO 80203"

    def _moved_payload(self):
        later = json.loads(json.dumps(HIT))
        later["data"]["taxInfo"]["year"] = 2026
        later["data"]["taxInfo"]["taxAmount"] = "13634.04"
        return later

    def test_an_unconfirmed_name_records_nothing(self):
        """The gate that stops a neighbour's bill becoming this client's
        history. It has to hold on the write, not just on the display: a row
        written now is read by the Dashboard and the Book later, which do
        not share the panel's gate."""
        self.assertIsNone(record_reading(_rec(557001, HIT, name_confirmed=False)))
        self.assertFalse(PropertyTaxReading.objects.filter(user_id=557001).exists())

    def test_a_not_found_outcome_records_nothing(self):
        self.assertIsNone(
            record_reading(_rec(557002, HIT, outcome=PropertyRecord.Outcome.NOT_FOUND))
        )
        self.assertFalse(PropertyTaxReading.objects.filter(user_id=557002).exists())

    def test_an_error_outcome_records_nothing(self):
        self.assertIsNone(
            record_reading(_rec(557003, HIT, outcome=PropertyRecord.Outcome.ERROR))
        )
        self.assertFalse(PropertyTaxReading.objects.filter(user_id=557003).exists())

    def test_an_owner_without_a_mortgage_is_still_recorded(self):
        """no_mortgage is taxable on purpose: they still get a county bill,
        and it may be their entire monthly housing cost. The HIT payload is
        used deliberately -- this tests the outcome gate alone, not the
        no-mortgage fixture, whose taxAmount is null for its own reasons."""
        reading = record_reading(
            _rec(557004, HIT, outcome=PropertyRecord.Outcome.NO_MORTGAGE)
        )
        self.assertIsNotNone(reading)
        self.assertEqual(reading.annual_amount, Decimal("10034.04"))

    def test_a_record_with_no_address_records_nothing(self):
        """Without the address the reading cannot be tied to a house, so it
        can never be safely compared against another."""
        self.assertIsNone(record_reading(_rec(557005, HIT, address_used="   ")))
        self.assertFalse(PropertyTaxReading.objects.filter(user_id=557005).exists())

    def test_two_houses_in_the_same_year_are_two_readings(self):
        """The unique key is (user, year, address). Keyed on (user, year)
        alone, the second house would silently overwrite the first and the
        client's old house would vanish from the record."""
        record_reading(_rec(557006, HIT))
        record_reading(_rec(557006, HIT, address_used=self.OTHER_HOUSE))

        rows = PropertyTaxReading.objects.filter(user_id=557006)
        self.assertEqual(rows.count(), 2)
        self.assertEqual(
            sorted(rows.values_list("address_used", flat=True)),
            sorted([TEST_ADDRESS, self.OTHER_HOUSE]),
        )

    def test_a_client_who_moved_is_not_compared_across_houses(self):
        """The reason the address is on the row at all.

        $10,034 at the old house and $13,634 at the new one is a move, not a
        36% assessment -- and nothing in the two figures says so. A rep would
        read it to the client as a tax rise.
        """
        record_reading(_rec(557007, HIT))
        record_reading(
            _rec(557007, self._moved_payload(), address_used=self.OTHER_HOUSE)
        )

        # The old house's reading is kept, not destroyed...
        self.assertEqual(PropertyTaxReading.objects.filter(user_id=557007).count(), 2)

        result = tax_for_client(557007)
        # ...but the client is shown the house they live in now, and no trend.
        self.assertEqual(result["snapshot"].annual_amount, Decimal("13634.04"))
        self.assertEqual(result["snapshot"].tax_year, 2026)
        self.assertIsNone(result["increase"])

    def test_two_years_at_the_same_house_still_compare(self):
        """The guard above must not cost us the case it exists to protect."""
        record_reading(_rec(557008, HIT))
        record_reading(_rec(557008, self._moved_payload()))

        change = tax_for_client(557008)["increase"]
        self.assertIsNotNone(change)
        self.assertEqual(change.annual_change, Decimal("3600.00"))

    def test_readings_we_cannot_place_are_not_shown(self):
        """When the current record stops being usable -- the name comes back
        unconfirmed on a later refresh -- we no longer know which house is
        theirs. The saved readings stay, but we show nothing rather than
        guessing from whichever rows happen to exist."""
        record_reading(_rec(557009, HIT))
        PropertyRecord.objects.filter(user_id=557009).update(name_confirmed=False)

        result = tax_for_client(557009)
        self.assertTrue(PropertyTaxReading.objects.filter(user_id=557009).exists())
        self.assertFalse(result["snapshot"].available)
        self.assertIsNone(result["increase"])
        self.assertEqual(result["readings"], [])


@override_settings(SECURE_SSL_REDIRECT=False)
class StoringAPayloadAlsoRecordsTheTaxTests(TestCase):
    """store_property_record overwrites PropertyRecord in place on every
    refresh. Without the reading write, each refresh destroys the previous
    county tax figure and the increase can never be computed, however long we
    wait."""

    databases = ["default", "for_auth"]

    def _user(self, user_id=556001):
        return Users.objects.create(
            user_id=user_id,
            first_name="QUINN",
            last_name="SAMPLE",
            address="1 MAIN ST",
            city="AURORA",
            state="CO",
            zip_code="80016",
        )

    def test_storing_a_hit_records_the_reading(self):
        from sales_app.completeness.store import store_property_record

        store_property_record(self._user(), HIT)
        self.assertEqual(
            PropertyTaxReading.objects.get(user_id=556001).annual_amount,
            Decimal("10034.04"),
        )

    def test_a_failed_call_does_not_record_a_reading(self):
        """A timeout is not a county saying anything. store.py already
        protects the deed columns from this; the tax reading needs the same
        guard or an ERROR payload's junk lands in the history."""
        from sales_app.completeness.store import store_property_record

        user = self._user(556002)
        store_property_record(user, HIT)
        before = PropertyTaxReading.objects.get(user_id=556002).annual_amount

        store_property_record(user, None)
        self.assertEqual(
            PropertyTaxReading.objects.get(user_id=556002).annual_amount, before
        )

    def test_a_refresh_preserves_the_earlier_year(self):
        """The erasure this ticket fixes, stated as a test."""
        from sales_app.completeness.store import store_property_record

        user = self._user(556003)
        store_property_record(user, HIT)
        later = json.loads(json.dumps(HIT))
        later["data"]["taxInfo"]["year"] = 2026
        later["data"]["taxInfo"]["taxAmount"] = "11000.00"
        store_property_record(user, later)

        self.assertEqual(PropertyRecord.objects.filter(user_id=556003).count(), 1)
        self.assertEqual(
            sorted(
                PropertyTaxReading.objects.filter(user_id=556003).values_list(
                    "tax_year", flat=True
                )
            ),
            [2025, 2026],
        )


@override_settings(SECURE_SSL_REDIRECT=False)
class TheBackfillCommandTests(TestCase):
    """The command that will be run by hand against production.

    Dry-run measured on the live database 2026-09-24: 1,085 property_records
    scanned, 1,042 readings, 43 skipped for having no tax amount, 0 skipped
    for having no year. The scanned count was 1,083 an hour earlier -- it
    ticks up whenever a rep opens a property page, which is also why the
    command has to be safe to re-run.
    """

    databases = ["default", "for_auth"]

    def _record(
        self,
        user_id,
        payload,
        outcome=PropertyRecord.Outcome.HIT,
        name_confirmed=True,
        address_used=TEST_ADDRESS,
    ):
        # name_confirmed defaults True: the backfill now refuses an
        # unconfirmed record, the same as the store hook (review of #405),
        # so a fixture without it would be testing the refusal by accident.
        PropertyRecord.objects.create(
            user_id=user_id,
            address_used=address_used,
            outcome=outcome,
            payload=payload,
            name_confirmed=name_confirmed,
        )

    def _run(self, **kwargs):
        from io import StringIO

        from django.core.management import call_command

        out = StringIO()
        call_command("backfill_property_tax_readings", stdout=out, **kwargs)
        return out.getvalue()

    #: The command reads EVERY PropertyRecord on file, so these assert over
    #: the fixtures' own clients rather than the whole table. A developer
    #: database restored from production carries thousands of real records,
    #: and a global count then measures the restore, not the command.
    FIXTURE_USERS = (559001, 559002, 559003)

    def _readings(self):
        return PropertyTaxReading.objects.filter(user_id__in=self.FIXTURE_USERS)

    def test_it_loads_the_payloads_already_on_file(self):
        self._record(559001, HIT)
        self._record(559002, HELOC)
        self._run()
        self.assertEqual(self._readings().count(), 2)
        self.assertEqual(
            PropertyTaxReading.objects.get(user_id=559001).annual_amount,
            Decimal("10034.04"),
        )

    def test_a_dry_run_writes_nothing(self):
        self._record(559003, HIT)
        output = self._run(dry_run=True)
        self.assertIn("nothing written", output)
        self.assertEqual(self._readings().count(), 0)

    def test_running_it_twice_does_not_double_the_rows(self):
        """It will be re-run -- the scanned count grows on its own as reps
        open property pages."""
        self._record(559004, HIT)
        self._run()
        self._run()
        self.assertEqual(PropertyTaxReading.objects.filter(user_id=559004).count(), 1)

    def test_a_failed_lookup_is_never_backfilled(self):
        """An ERROR row's payload is whatever came back from a failed call,
        not a county answer."""
        self._record(559005, HIT, outcome=PropertyRecord.Outcome.ERROR)
        self._run()
        self.assertFalse(PropertyTaxReading.objects.filter(user_id=559005).exists())

    def test_a_payload_with_no_amount_is_counted_not_crashed_on(self):
        self._record(559006, NO_MORTGAGE, outcome=PropertyRecord.Outcome.NO_MORTGAGE)
        output = self._run()
        self.assertIn("skipped, no tax amount   : 1", output)
        self.assertFalse(PropertyTaxReading.objects.filter(user_id=559006).exists())

    def test_an_unconfirmed_record_is_never_backfilled(self):
        """The backfill is the path that writes thousands of rows in one go,
        so the gate matters more here than anywhere: it had the outcome check
        and not the name check (review of #405)."""
        self._record(559007, HIT, name_confirmed=False)
        self._run()
        self.assertFalse(PropertyTaxReading.objects.filter(user_id=559007).exists())

    def test_a_record_without_an_address_is_never_backfilled(self):
        self._record(559008, HIT, address_used="")
        self._run()
        self.assertFalse(PropertyTaxReading.objects.filter(user_id=559008).exists())

    def _comparable(self, output):
        """The "comparable" line, parsed.

        Asserted below as a DELTA rather than an absolute: this line counts
        the whole table, and a developer database restored from production
        starts with rows of its own, the same reason _readings() is scoped.
        """
        for line in output.splitlines():
            if "comparable" in line:
                return int(line.rsplit(":", 1)[1])
        self.fail("the command printed no comparable count:\n" + output)

    def _extra_reading(self, user_id, *, tax_year, address_used=TEST_ADDRESS):
        PropertyTaxReading.objects.create(
            user_id=user_id,
            tax_year=tax_year,
            address_used=address_used,
            annual_amount=Decimal("11000.00"),
        )

    def test_the_comparable_count_counts_clients_not_spare_rows(self):
        """It was total - clients, which counts extra ROWS: one client with
        three years read as TWO comparable clients (review of #405).

        Three rows, not two, on purpose. With two the old arithmetic happens
        to give the right answer -- one client, one spare row -- so a
        two-row fixture would pass either way and prove nothing.
        """
        self._record(559009, HIT)
        base = self._comparable(self._run())

        self._extra_reading(559009, tax_year=2026)
        self._extra_reading(559009, tax_year=2027)
        # One client became comparable, not two.
        self.assertEqual(self._comparable(self._run()), base + 1)

    def test_the_comparable_count_does_not_count_a_move(self):
        """Two tax years either side of a move are two houses, and
        tax_for_client will not compare them. The number reps and Salvador
        read off this line is "how many clients can we show a change for",
        so it must not promise what the Portal then refuses to show."""
        self._record(559010, HIT)
        base = self._comparable(self._run())

        self._extra_reading(
            559010, tax_year=2026, address_used="9 OAK AVE, DENVER CO 80203"
        )
        self.assertEqual(self._comparable(self._run()), base)


@override_settings(SECURE_SSL_REDIRECT=False)
class ThePanelGateTests(TestCase):
    databases = ["default", "for_auth"]

    def setUp(self):
        self.user_id = 557001
        record_reading(_rec(self.user_id, HIT))

    def _record(self, **kwargs):
        defaults = {
            "user_id": self.user_id,
            "address_used": "1 MAIN ST, AURORA CO 80016",
            "outcome": PropertyRecord.Outcome.HIT,
            "name_confirmed": True,
        }
        defaults.update(kwargs)
        PropertyRecord.objects.update_or_create(
            user_id=defaults.pop("user_id"), defaults=defaults
        )

    def test_a_confirmed_record_shows_the_figure(self):
        from sales_app.views import property_tax_panel

        self._record()
        panel = property_tax_panel(self.user_id)
        self.assertTrue(panel["available"])
        self.assertEqual(panel["snapshot"].annual_amount, Decimal("10034.04"))

    def test_an_unconfirmed_name_shows_nothing(self):
        """A tax figure is an attribute of a PARCEL. An unconfirmed name means
        we are not sure the parcel is this client's, and a neighbour's or a
        prior owner's bill is worse than no bill."""
        from sales_app.views import property_tax_panel

        self._record(name_confirmed=False)
        self.assertFalse(property_tax_panel(self.user_id)["available"])

    def test_a_client_who_owns_outright_still_sees_their_tax(self):
        """NO_MORTGAGE is the vendor answering that there is no lien, not a
        failure. 97 rows on file. For these clients the tax bill may be the
        whole of their monthly housing cost, so excluding them would hide the
        figure from exactly the people it matters most to."""
        from sales_app.views import property_tax_panel

        self._record(outcome=PropertyRecord.Outcome.NO_MORTGAGE)
        self.assertTrue(property_tax_panel(self.user_id)["available"])

    def test_a_failed_or_missing_lookup_shows_nothing(self):
        from sales_app.views import property_tax_panel

        for outcome in (PropertyRecord.Outcome.ERROR, PropertyRecord.Outcome.NOT_FOUND):
            with self.subTest(outcome=outcome):
                self._record(outcome=outcome)
                self.assertFalse(property_tax_panel(self.user_id)["available"])

    def test_a_missing_readings_table_costs_the_figure_not_the_page(self):
        """Production migrations here are run by hand, so there is a window
        between deploy and migrate where property_tax_readings does not
        exist. user_detail turns any exception into a full error page, so
        without this guard that window costs every client their whole
        profile for a display-only figure."""
        from django.db import DatabaseError

        from sales_app.views import property_tax_panel

        self._record()
        with patch(
            "sales_app.views.tax_for_client", side_effect=DatabaseError("no table")
        ):
            panel = property_tax_panel(self.user_id)
        self.assertFalse(panel["available"])
        self.assertIsNone(panel["increase"])

    def test_a_calculation_bug_is_not_swallowed(self):
        """The guard above is django.db.Error only, on purpose: a mistake in
        the tax maths must fail loudly, not quietly render as 'no data'."""
        from sales_app.views import property_tax_panel

        self._record()
        with patch("sales_app.views.tax_for_client", side_effect=ValueError("bug")):
            with self.assertRaises(ValueError):
                property_tax_panel(self.user_id)

    def test_no_property_record_at_all_shows_nothing(self):
        from sales_app.views import property_tax_panel

        PropertyRecord.objects.filter(user_id=self.user_id).delete()
        panel = property_tax_panel(self.user_id)
        self.assertFalse(panel["available"])
        self.assertIsNone(panel["increase"])


@override_settings(SECURE_SSL_REDIRECT=False)
class ThePageTests(TestCase):
    """What a rep actually sees on the Portal."""

    databases = ["default", "for_auth"]

    def setUp(self):
        self.user = Users.objects.create(
            user_id=558001,
            first_name="QUINN",
            last_name="SAMPLE",
            address="1 MAIN ST",
            city="AURORA",
            state="CO",
            zip_code="80016",
        )
        # The page renders from calculated_data, which is None without a
        # financial_status row -- the profile 500s before reaching anything
        # this ticket touches. property_taxes is set to a DIFFERENT figure
        # from the county one on purpose: the two must both appear.
        FinancialStatus.objects.create(
            user_id=self.user.user_id,
            created_at=date.today(),
            new_term_with_goodloan=360,
            level=8,
            home_market_value=Decimal("775000"),
            property_taxes=Decimal("7200.00"),
        )
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)
        rep = get_user_model().objects.create_user(
            username="rep312", password="pw12345!"
        )
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        otp = patch("sales_app.middleware.devices_for_user", return_value=[device])
        otp.start()
        self.addCleanup(otp.stop)

    def _render(self):
        response = self.client.get(f"/user/{self.user.user_id}/")
        self.assertEqual(response.status_code, 200, response.content[:300])
        return response.content.decode()

    def _confirmed_record(self):
        PropertyRecord.objects.update_or_create(
            user_id=self.user.user_id,
            defaults={
                "address_used": "1 MAIN ST, AURORA CO 80016",
                "outcome": PropertyRecord.Outcome.HIT,
                "payload": HIT,
                "name_confirmed": True,
            },
        )

    def test_the_figure_and_its_year_render_together(self):
        self._confirmed_record()
        record_reading(_rec(self.user.user_id, HIT))
        html = self._render()
        self.assertIn("Assessed tax 2025", html)
        self.assertIn("10,034", html)  # whole dollars (round-once)
        self.assertIn("836/mo", html)

    def test_the_monthly_is_on_the_assessed_line_not_its_own(self):
        """Salvador, comment 17693 on EXSTNGIMPL-358: "'$370/mo' goes on the
        same line as the assessed tax: '$4,444 ($370/mo)'. Right now it floats
        above 'Tax Change' and reads as part of that row." One figure, one
        line, one slot -- so the dot annotates both halves of it."""
        self._confirmed_record()
        record_reading(_rec(self.user.user_id, HIT))
        flat = re.sub(r"\s+", " ", self._render())
        match = re.search(r'id="property-tax-figure".*?</p>', flat)
        self.assertIsNotNone(match, "the assessed-tax figure did not render")
        line = re.sub(r"<[^>]+>", " ", match.group(0))
        self.assertRegex(line, r"\$10,034 \(\$836/mo\)")

    def test_one_see_the_math_per_row(self):
        """Salvador, 17693: "one button per row, at the end of the line. Right
        now it splits the sentence in two." The monthly key is the one kept --
        its formula derives from the annual figure, so nothing is lost."""
        from sales_app import show_the_math

        steps = show_the_math.MATH["propertyTax.snapshot.monthly_amount"][0]
        self.assertTrue(
            any("taxInfo.taxAmount" in line for line in steps),
            "the kept button no longer says where the annual figure came from",
        )
        source = (PARTIALS / "_property_tax.html").read_text()
        for row in re.findall(r"<p[ >].*?</p>", source, re.DOTALL):
            self.assertLessEqual(
                row.count("see_the_math"), 1, "two buttons in one row: %s" % row[:120]
            )

    def test_no_tax_change_row_until_there_is_a_change_to_report(self):
        """REVERSES 312's original call, on Salvador's instruction (comment
        17693 on EXSTNGIMPL-358): "'Only one year on file' will show on every
        client for about a year. Show the row only when there's a real
        increase."

        312 narrated the absence so a rep could not read a blank row as "the
        tax did not move". His call to reverse, and it makes this block match
        358's below it, which has always been absent rather than blank.

        `increase` is None for every client today, so this is the only
        tax-change row anyone currently sees.
        """
        self._confirmed_record()
        record_reading(_rec(self.user.user_id, HIT))
        html = self._render()
        self.assertIn("Assessed tax 2025", html)  # the row above still renders
        self.assertNotIn("no change to report yet", html.lower())
        self.assertNotIn("Tax change", html)

    def test_the_page_never_forecasts(self):
        self._confirmed_record()
        record_reading(_rec(self.user.user_id, HIT))
        html = self._render().lower()
        for invented in ("may increase again", "expected increase", "next increase"):
            self.assertNotIn(invented, html)

    def test_a_client_with_no_tax_data_gets_a_clean_page(self):
        """Degrades gracefully -- the AC's words. The section is absent, not
        blank, and the rest of the profile is untouched."""
        html = self._render()
        self.assertNotIn("Assessed tax", html)
        self.assertIn("Property taxes", html)

    def _second_year(self, amount):
        later = json.loads(json.dumps(HIT))
        later["data"]["taxInfo"]["year"] = 2026
        later["data"]["taxInfo"]["taxAmount"] = amount
        return later

    def _rendered_change(self):
        """The "Tax change" line with its whitespace collapsed.

        The template puts the direction, the figure and the years on separate
        source lines, so the assertions below would pass or fail on
        indentation rather than on wording without this.
        """
        html = re.sub(r"\s+", " ", self._render())
        match = re.search(r'id="property-tax-increase".*?</div>\s*</div>', html)
        self.assertIsNotNone(match, "the page rendered no tax-change row")
        return re.sub(r"<[^>]+>", " ", match.group(0))

    def test_a_rise_reads_as_a_rise(self):
        self._confirmed_record()
        record_reading(_rec(self.user.user_id, HIT))
        record_reading(_rec(self.user.user_id, self._second_year("10334.04")))

        line = self._rendered_change()
        self.assertIn("Up $25/mo", line)
        self.assertIn("($300/yr)", line)
        self.assertIn("from 2025 to 2026", line)

    def test_a_fall_does_not_render_two_minus_signs(self):
        """ "Down $-25.00/mo" -- the direction is in the word, so it must not
        also be in the figure (review of #405)."""
        self._confirmed_record()
        record_reading(_rec(self.user.user_id, HIT))
        record_reading(_rec(self.user.user_id, self._second_year("9734.04")))

        line = self._rendered_change()
        self.assertIn("Down $25/mo", line)
        self.assertNotIn("-25", line)
        self.assertNotIn("-300", line)

    def test_a_reassessment_that_changed_nothing_gets_its_own_words(self):
        """A bill that was reassessed and did not move is a real outcome and
        a reassuring one. It rendered as "Down $0.00" (review of #405), which
        reads as a decrease the rep then has to explain away."""
        self._confirmed_record()
        record_reading(_rec(self.user.user_id, HIT))
        record_reading(_rec(self.user.user_id, self._second_year("10034.04")))

        line = self._rendered_change()
        self.assertIn("No change", line)
        self.assertIn("from 2025 to 2026", line)
        self.assertNotIn("Down", line)
        self.assertNotIn("$0.00", line)

    def test_the_estimate_row_is_untouched(self):
        """financial_status.property_taxes feeds the escrow and payment maths
        positionally (data[17]). This ticket adds a figure beside it and must
        never replace it."""
        self._confirmed_record()
        record_reading(_rec(self.user.user_id, HIT))
        html = self._render()
        self.assertIn("Property taxes", html)
        self.assertIn("Assessed tax 2025", html)
