"""Tests for the dedupe_soft_pull_entries command.

TestCase (not SimpleTestCase) -- these need the database. Run this module by
name; never run the full suite, which hangs in test_database.

The command deletes production rows, so what these mostly prove is what it
REFUSES to delete: different lenders, distinct account identities, zero-value
rows, and anything at all without --apply.
"""

from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from sales_app.models import SoftPullEntry


def make_entry(**overrides):
    fields = {
        "user_id": 100,
        "user_fin_id": 10,
        "category": SoftPullEntry.Category.REVOLVING,
        "balance_amount": Decimal("1500.00"),
        "payment_amount": Decimal("45.00"),
        "lender": "CHASE",
        "flag_for_including": True,
    }
    fields.update(overrides)
    return SoftPullEntry.objects.create(**fields)


def run(*args):
    out = StringIO()
    call_command("dedupe_soft_pull_entries", *args, stdout=out)
    return out.getvalue()


class TestCollapsesRealDuplicates(TestCase):
    def test_a_same_lender_pair_collapses_to_one_row(self):
        make_entry()
        make_entry()
        run("--apply")
        self.assertEqual(SoftPullEntry.objects.count(), 1)

    def test_the_row_carrying_repull_metadata_survives(self):
        tokened = make_entry(client_token="abc123")
        bare = make_entry()  # newer, but nothing for a re-pull to match on
        run("--apply")
        surviving = list(SoftPullEntry.objects.values_list("id", flat=True))
        self.assertEqual(surviving, [tokened.id])
        self.assertNotIn(bare.id, surviving)

    def test_the_newest_wins_when_metadata_ties(self):
        make_entry()
        newest = make_entry()
        run("--apply")
        self.assertEqual(
            list(SoftPullEntry.objects.values_list("id", flat=True)), [newest.id]
        )

    def test_an_exclusion_on_any_copy_carries_to_the_survivor(self):
        make_entry(flag_for_including=False)
        make_entry(flag_for_including=True)
        run("--apply")
        survivor = SoftPullEntry.objects.get()
        self.assertFalse(survivor.flag_for_including)

    def test_rows_that_are_not_duplicates_are_left_alone(self):
        make_entry()
        make_entry(balance_amount=Decimal("1600.00"))
        run("--apply")
        self.assertEqual(SoftPullEntry.objects.count(), 2)

    def test_duplicates_are_not_collapsed_across_two_users(self):
        make_entry(user_id=100)
        make_entry(user_id=200)
        run("--apply")
        self.assertEqual(SoftPullEntry.objects.count(), 2)


class TestRefusesToCollapse(TestCase):
    def test_a_different_lender_group_is_reported_but_never_deleted(self):
        make_entry(lender="CHASE")
        make_entry(lender="CHASE BANK USA")
        output = run("--apply")
        self.assertEqual(SoftPullEntry.objects.count(), 2)
        self.assertIn("different-lender (reported only): 1 group(s)", output)

    def test_lender_matching_ignores_case_and_whitespace(self):
        make_entry(lender="  chase   bank ")
        make_entry(lender="CHASE BANK")
        run("--apply")
        self.assertEqual(SoftPullEntry.objects.count(), 1)

    def test_two_distinct_client_tokens_are_two_real_accounts(self):
        make_entry(client_token="tok-a")
        make_entry(client_token="tok-b")
        run("--apply")
        self.assertEqual(SoftPullEntry.objects.count(), 2)

    def test_one_token_and_one_bare_row_still_collapses(self):
        make_entry(client_token="tok-a")
        make_entry()
        run("--apply")
        self.assertEqual(SoftPullEntry.objects.count(), 1)

    def test_two_distinct_account_masks_are_two_cards_from_one_issuer(self):
        make_entry(account_mask="X9968")
        make_entry(account_mask="X1121")
        run("--apply")
        self.assertEqual(SoftPullEntry.objects.count(), 2)

    def test_zero_value_rows_are_held_back_by_default(self):
        make_entry(balance_amount=Decimal("0.00"), payment_amount=Decimal("0.00"))
        make_entry(balance_amount=Decimal("0.00"), payment_amount=Decimal("0.00"))
        run("--apply")
        self.assertEqual(SoftPullEntry.objects.count(), 2)

    def test_zero_value_rows_collapse_when_asked_for(self):
        make_entry(balance_amount=Decimal("0.00"), payment_amount=Decimal("0.00"))
        make_entry(balance_amount=Decimal("0.00"), payment_amount=Decimal("0.00"))
        run("--apply", "--include-zero-value")
        self.assertEqual(SoftPullEntry.objects.count(), 1)

    def test_rows_from_two_fin_id_snapshots_are_held_back_by_default(self):
        make_entry(user_fin_id=10)
        make_entry(user_fin_id=11)
        run("--apply")
        self.assertEqual(SoftPullEntry.objects.count(), 2)

    def test_rows_from_two_fin_id_snapshots_collapse_when_asked_for(self):
        make_entry(user_fin_id=10)
        make_entry(user_fin_id=11)
        run("--apply", "--across-fin-ids")
        self.assertEqual(SoftPullEntry.objects.count(), 1)


class TestAuditMode(TestCase):
    def test_without_apply_nothing_is_written(self):
        make_entry()
        make_entry()
        output = run()
        self.assertEqual(SoftPullEntry.objects.count(), 2)
        self.assertIn("no --apply: nothing written", output)

    def test_the_audit_counts_groups_users_and_rows(self):
        make_entry(user_id=100)
        make_entry(user_id=100)
        make_entry(user_id=200)
        make_entry(user_id=200)
        output = run()
        self.assertIn("2 duplicate group(s) across 2 user(s)", output)
        self.assertIn("collapsible: 2 group(s) across 2 user(s), 2 row(s)", output)

    def test_limit_caps_the_groups_touched(self):
        make_entry(user_id=100)
        make_entry(user_id=100)
        make_entry(user_id=200)
        make_entry(user_id=200)
        run("--apply", "--limit", "1")
        self.assertEqual(SoftPullEntry.objects.count(), 3)

    def test_sample_prints_the_rows_behind_a_group(self):
        kept = make_entry(client_token="tok-a")
        doomed = make_entry()
        output = run("--sample", "5")
        self.assertIn(f"KEEP   id={kept.id}", output)
        self.assertIn(f"delete id={doomed.id}", output)
