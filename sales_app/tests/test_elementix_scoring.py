"""Tests for scoring an Elementix trial against our own ground truth.

SimpleTestCase: pure dict-in/dict-out, no models, no database — same reason as
test_prefi_mapping.py. The scoring math must be trustworthy before we point it
at a paid vendor trial, so it is exercised entirely on fixtures.
"""

from django.test import SimpleTestCase

from sales_app.utils.elementix.scoring import normalize_entity_name, score_cohort


class TestMatchRate(SimpleTestCase):
    def test_match_rate_is_matched_users_over_submitted_users(self):
        ground_truth = [
            {"user_id": 1},
            {"user_id": 2},
            {"user_id": 3},
            {"user_id": 4},
        ]
        responses = {
            1: {"matched": True},
            3: {"matched": True},
        }

        result = score_cohort(ground_truth, responses)

        self.assertEqual(result["submitted"], 4)
        self.assertEqual(result["matched"], 2)
        self.assertEqual(result["match_rate"], 0.5)

    def test_empty_cohort_scores_zero_instead_of_dividing_by_zero(self):
        result = score_cohort([], {})

        self.assertEqual(result["submitted"], 0)
        self.assertEqual(result["match_rate"], 0.0)


class TestEntityNameNormalization(SimpleTestCase):
    def test_casing_punctuation_and_llc_spelling_do_not_break_equality(self):
        self.assertEqual(
            normalize_entity_name("Onyx Equities, L.L.C."),
            normalize_entity_name("ONYX EQUITIES LLC"),
        )

    def test_distinct_entities_stay_distinct(self):
        self.assertNotEqual(
            normalize_entity_name("Onyx Equities LLC"),
            normalize_entity_name("Onyx Holdings LLC"),
        )

    def test_corporate_suffix_absence_does_not_break_equality(self):
        """We store "Nationstar Mortgage"; a recorded deed says
        "NATIONSTAR MORTGAGE, LLC". Same lender."""
        self.assertEqual(
            normalize_entity_name("Nationstar Mortgage"),
            normalize_entity_name("NATIONSTAR MORTGAGE, LLC"),
        )

    def test_trailing_na_on_a_bank_name_is_folded(self):
        self.assertEqual(
            normalize_entity_name("Wells Fargo Bank"),
            normalize_entity_name("WELLS FARGO BANK, N.A."),
        )

    def test_stripping_suffixes_never_empties_a_name(self):
        """A company literally named "LLC" must not normalize to nothing and
        then compare equal to every other stripped-empty name."""
        self.assertNotEqual(normalize_entity_name("LLC"), "")


class TestEntityRecall(SimpleTestCase):
    def test_recall_is_fraction_of_known_entities_the_vendor_returned(self):
        ground_truth = [
            {"user_id": 1, "known_entities": ["Alpha LLC", "Beta LLC"]},
        ]
        responses = {
            1: {"matched": True, "entities": ["Alpha, L.L.C."]},
        }

        result = score_cohort(ground_truth, responses)

        self.assertEqual(result["entity_recall"], 0.5)

    def test_users_with_no_known_entities_are_excluded_from_recall(self):
        """Otherwise they score a free 1.0 (or 0.0) and skew the headline."""
        ground_truth = [
            {"user_id": 1, "known_entities": ["Alpha LLC"]},
            {"user_id": 2, "known_entities": []},
        ]
        responses = {
            1: {"matched": True, "entities": ["Alpha LLC"]},
            2: {"matched": True, "entities": ["Gamma LLC"]},
        }

        result = score_cohort(ground_truth, responses)

        self.assertEqual(result["entity_recall"], 1.0)
        self.assertEqual(result["entity_recall_users"], 1)

    def test_unmatched_user_recalls_nothing_but_still_counts_against_us(self):
        ground_truth = [
            {"user_id": 1, "known_entities": ["Alpha LLC"]},
            {"user_id": 2, "known_entities": ["Beta LLC"]},
        ]
        responses = {1: {"matched": True, "entities": ["Alpha LLC"]}}

        result = score_cohort(ground_truth, responses)

        self.assertEqual(result["entity_recall"], 0.5)
        self.assertEqual(result["entity_recall_users"], 2)


class TestContactAccuracy(SimpleTestCase):
    def test_email_comparison_ignores_casing_and_whitespace(self):
        ground_truth = [
            {"user_id": 1, "verified_emails": ["Rep@Example.COM"]},
        ]
        responses = {
            1: {"matched": True, "emails": [" rep@example.com "]},
        }

        result = score_cohort(ground_truth, responses)

        self.assertEqual(result["contact_accuracy"], 1.0)

    def test_phone_comparison_ignores_formatting_and_country_code(self):
        ground_truth = [
            {"user_id": 1, "verified_phones": ["+12155551234"]},
        ]
        responses = {
            1: {"matched": True, "phones": ["(215) 555-1234"]},
        }

        result = score_cohort(ground_truth, responses)

        self.assertEqual(result["contact_accuracy"], 1.0)

    def test_accuracy_is_precision_over_contacts_the_vendor_actually_returned(self):
        """Their 80% claim is precision: of what they hand back, how much is right."""
        ground_truth = [
            {"user_id": 1, "verified_emails": ["good@example.com"]},
        ]
        responses = {
            1: {
                "matched": True,
                "emails": ["good@example.com", "wrong@example.com"],
            },
        }

        result = score_cohort(ground_truth, responses)

        self.assertEqual(result["contact_accuracy"], 0.5)
        self.assertEqual(result["contacts_returned"], 2)

    def test_users_we_cannot_verify_are_excluded_from_accuracy(self):
        """No verified contact on our side means we cannot grade the answer."""
        ground_truth = [
            {"user_id": 1, "verified_emails": ["good@example.com"]},
            {"user_id": 2, "verified_emails": [], "verified_phones": []},
        ]
        responses = {
            1: {"matched": True, "emails": ["good@example.com"]},
            2: {"matched": True, "emails": ["unknowable@example.com"]},
        }

        result = score_cohort(ground_truth, responses)

        self.assertEqual(result["contact_accuracy"], 1.0)
        self.assertEqual(result["contacts_returned"], 1)
