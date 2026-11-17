"""Tests for the attach_collections_to_rows backfill command.

TestCase (not SimpleTestCase) -- these need the database. Run this module by
name; never run the full suite, which hangs in test_database.

The command writes a JOIN column on real consumers' stored credit facts, so
what these mostly prove is what it REFUSES to attach: a closed charge-off, an
ambiguous lender, a row from another financial_status revision, a token a pull
already set, and anything at all without --apply.
"""

from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from sales_app.models import SoftPullAdverseItem, SoftPullEntry


def make_row(**overrides):
    fields = {
        "user_id": 100,
        "user_fin_id": 10,
        "category": SoftPullEntry.Category.REVOLVING,
        "balance_amount": Decimal("1234.00"),
        "payment_amount": Decimal("35.00"),
        "lender": "SAMPLE CHARGED OFF CO",
        "client_token": "tok-charged",
        "flag_for_including": True,
    }
    fields.update(overrides)
    return SoftPullEntry.objects.create(**fields)


def make_collection(**overrides):
    fields = {
        "user_id": 100,
        "user_fin_id": 10,
        "kind": SoftPullAdverseItem.Kind.COLLECTION,
        "lender": "SAMPLE CHARGED OFF CO",
        "account_status": "OPEN",
        "remark": "Charged off account.",
        "opened_year": 2022,
        "balance_amount": Decimal("1234.00"),
    }
    fields.update(overrides)
    return SoftPullAdverseItem.objects.create(**fields)


def run(*args):
    out = StringIO()
    call_command("attach_collections_to_rows", *args, stdout=out)
    return out.getvalue()


class TestAttaches(TestCase):
    def test_an_open_collection_attaches_to_its_row(self):
        make_row()
        item = make_collection()
        run("--apply")
        item.refresh_from_db()
        self.assertEqual(item.matched_client_token, "tok-charged")

    def test_the_default_run_writes_nothing(self):
        """Same guard dedupe_soft_pull_entries carries: .env points at
        production RDS, so the default run is a read-only audit."""
        make_row()
        item = make_collection()
        output = run()
        item.refresh_from_db()
        self.assertIsNone(item.matched_client_token)
        self.assertIn("1 would attach", output)
        self.assertIn("Read-only audit", output)

    def test_a_re_run_is_idempotent(self):
        make_row()
        item = make_collection()
        run("--apply")
        self.assertIn("Nothing to do", run("--apply"))
        item.refresh_from_db()
        self.assertEqual(item.matched_client_token, "tok-charged")


class TestRefusals(TestCase):
    def test_a_closed_collection_never_attaches(self):
        """Rule 1. A closed charge-off filed against a live account paints a
        current debt with a dead one's history."""
        make_row()
        item = make_collection(account_status="CLOSED")
        run("--apply")
        item.refresh_from_db()
        self.assertIsNone(item.matched_client_token)
        # Not vacuous: an open row of that exact lender IS on file.
        self.assertTrue(
            SoftPullEntry.objects.filter(lender="SAMPLE CHARGED OFF CO").exists()
        )

    def test_two_rows_at_one_lender_attach_to_neither(self):
        """Rule 3, and the reason the command reads hand-entered rows too: a
        tradeline a rep typed under the same lender name is a second
        candidate, and "one of these two accounts" is not a match."""
        make_row()
        make_row(client_token=None)  # hand-entered, same lender
        item = make_collection()
        run("--apply")
        item.refresh_from_db()
        self.assertIsNone(item.matched_client_token)

    def test_a_row_from_another_revision_is_not_matched(self):
        """Scoped by user_id AND user_fin_id, exactly as the page scopes.
        3,271 clients carry more than one financial_status revision, and
        matching across them files a charge-off against an account from a
        different snapshot of the file."""
        make_row(user_fin_id=11)
        item = make_collection(user_fin_id=10)
        run("--apply")
        item.refresh_from_db()
        self.assertIsNone(item.matched_client_token)

    def test_a_token_a_pull_already_set_is_left_alone(self):
        """A pull saw its own row set -- better evidence than anything
        recoverable here -- so an existing token is never recomputed, even
        when the rows now on file would produce a different answer."""
        make_row(client_token="tok-current")
        item = make_collection(matched_client_token="tok-from-the-pull")
        run("--apply")
        item.refresh_from_db()
        self.assertEqual(item.matched_client_token, "tok-from-the-pull")

    def test_a_late_pay_item_is_never_touched(self):
        """This command owns the collection join only. _persist_adverse has
        always written the late-pay one."""
        make_row()
        late = SoftPullAdverseItem.objects.create(
            user_id=100, user_fin_id=10,
            kind=SoftPullAdverseItem.Kind.LATE_PAY,
            lender="SAMPLE CHARGED OFF CO", account_status="Open",
            detail="30 - 01/26", worst_severity_days=30,
            history_shape="dated", event_count=1,
        )
        run("--apply")
        late.refresh_from_db()
        self.assertIsNone(late.matched_client_token)

    def test_a_scope_with_no_saved_rows_is_reported_not_crashed(self):
        """A pull persists no soft_pull_entries until a rep clicks Save, so a
        person can hold collections with no rows at all to match against."""
        item = make_collection()
        output = run("--apply")
        item.refresh_from_db()
        self.assertIsNone(item.matched_client_token)
        self.assertIn("1 scope(s) had no saved rows", output)

    def test_an_unrelated_lender_does_not_attach(self):
        make_row(lender="SOME OTHER BANK", client_token="tok-other")
        item = make_collection()
        run("--apply")
        item.refresh_from_db()
        self.assertIsNone(item.matched_client_token)
