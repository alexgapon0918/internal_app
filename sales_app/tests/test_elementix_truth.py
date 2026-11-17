"""Tests for turning our own records into gradable ground truth.

What we can actually grade Elementix against, measured on prod:

* lender on financial_status ...... 201,176 rows  -> gradable at scale
* email / phone on users .......... 187k / 221k   -> our record, self-reported
* Pre-Fi confirmed identity ....... 32 users      -> independently verified

The tiering matters: a contact we merely hold is weaker evidence than one a
bureau pull confirmed, and the report must not blur the two.
"""

from django.test import SimpleTestCase

from sales_app.utils.elementix.truth import to_cohort_row


class TestCohortRow(SimpleTestCase):
    def test_identity_fields_are_carried_through(self):
        row = to_cohort_row(
            user={
                "user_id": 225093,
                "first_name": "ANDREW",
                "last_name": "COLE",
                "address": "12 Main St",
                "city": "Huntsville",
                "state": "AL",
                "zip_code": "35801",
            },
            lender="Rocket Mortgage",
        )

        self.assertEqual(row["user_id"], 225093)
        self.assertEqual(row["last_name"], "COLE")
        self.assertEqual(row["state"], "AL")

    def test_lender_on_record_becomes_a_gradable_expectation(self):
        row = to_cohort_row(user={"user_id": 1}, lender="Rocket Mortgage")

        self.assertEqual(row["known_entities"], ["Rocket Mortgage"])

    def test_blank_lender_leaves_the_user_ungradable_for_recall(self):
        row = to_cohort_row(user={"user_id": 1}, lender="")

        self.assertEqual(row["known_entities"], [])

    def test_contacts_we_hold_are_recorded_as_verified_contacts(self):
        row = to_cohort_row(
            user={"user_id": 1, "email": "a@example.com", "phone_number": "+12155551234"},
            lender=None,
        )

        self.assertEqual(row["verified_emails"], ["a@example.com"])
        self.assertEqual(row["verified_phones"], ["+12155551234"])

    def test_blank_contacts_do_not_become_empty_string_entries(self):
        row = to_cohort_row(user={"user_id": 1, "email": "", "phone_number": None}, lender=None)

        self.assertEqual(row["verified_emails"], [])
        self.assertEqual(row["verified_phones"], [])

    def test_prefi_confirmed_identity_is_flagged_as_the_stronger_tier(self):
        row = to_cohort_row(user={"user_id": 1}, lender=None, prefi_confirmed=True)

        self.assertTrue(row["prefi_confirmed"])

    def test_identity_is_unconfirmed_by_default(self):
        row = to_cohort_row(user={"user_id": 1}, lender=None)

        self.assertFalse(row["prefi_confirmed"])
