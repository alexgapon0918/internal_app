"""Tests for building a BLIND Elementix submission.

The whole trial is only worth running if the vendor cannot see the answers.
Two leaks would invalidate it:

* sending our known entities -- entity recall becomes an echo test
* sending our verified emails/phones -- contact accuracy becomes an echo test

Those are the properties these tests lock down. Pure dict-in/dict-out, no DB.
"""

from django.test import SimpleTestCase

from sales_app.utils.elementix.cohort import (
    SUBMISSION_FIELDS,
    build_submission,
    ref_for_user,
)

COHORT = [
    {
        "user_id": 225093,
        "first_name": "ANDREW",
        "last_name": "COLE",
        "address": "12 Main St",
        "city": "Huntsville",
        "state": "AL",
        "zip_code": "35801",
        "email": "andrew@example.com",
        "phone_number": "+12155551234",
        "known_entities": ["Cole Holdings LLC"],
        "verified_emails": ["andrew@example.com"],
        "verified_phones": ["+12155551234"],
    }
]


class TestSubmissionIsBlind(SimpleTestCase):
    def test_submission_never_carries_our_known_entities(self):
        rows, _ = build_submission(COHORT)

        self.assertNotIn("known_entities", rows[0])

    def test_submission_never_carries_contact_data(self):
        """Sending email/phone would make contact accuracy an echo test."""
        rows, _ = build_submission(COHORT)

        for leaked in ("email", "phone_number", "verified_emails", "verified_phones"):
            self.assertNotIn(leaked, rows[0])

    def test_submission_carries_only_the_declared_identity_fields(self):
        rows, _ = build_submission(COHORT)

        self.assertEqual(set(rows[0]), set(SUBMISSION_FIELDS))

    def test_submission_carries_the_identity_fields_needed_to_search(self):
        rows, _ = build_submission(COHORT)

        self.assertEqual(rows[0]["first_name"], "ANDREW")
        self.assertEqual(rows[0]["last_name"], "COLE")
        self.assertEqual(rows[0]["address"], "12 Main St")
        self.assertEqual(rows[0]["zip_code"], "35801")


class TestOpaqueRef(SimpleTestCase):
    def test_ref_does_not_expose_our_user_id(self):
        rows, _ = build_submission(COHORT)

        self.assertNotIn("user_id", rows[0])
        self.assertNotIn("225093", rows[0]["ref"])

    def test_ref_is_stable_across_runs(self):
        self.assertEqual(ref_for_user(225093), ref_for_user(225093))

    def test_different_users_get_different_refs(self):
        self.assertNotEqual(ref_for_user(225093), ref_for_user(219216))

    def test_ref_map_resolves_back_to_the_user(self):
        rows, ref_map = build_submission(COHORT)

        self.assertEqual(ref_map[rows[0]["ref"]], 225093)
