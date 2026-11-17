"""EXSTNGIMPL-395: Spouse Name follows the title's co-owner.

Every title record stored through completeness/store.py is applied to the
client's Spouse Name (financial_status.wife_husband_names), and the
sync_title_spouses command catches up records stored before that.

The rule, owner decision 2026-10-14: the title wins unless a rep edited the
value by hand, and a rep's edit stands until the title's spouse changes.

Tested on the cases the ticket names: a client with a spouse on title, a client
with no spouse on title, and a client whose title owners changed.

Run this module on its own -- see test_add_spouse_356 for why.
"""

from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import SimpleTestCase

from sales_app import provenance, title_spouse
from sales_app.completeness import spouse_sync
from sales_app.completeness.store import store_property_record
from sales_app.models import FieldProvenance, FinancialStatus, PropertyRecord
from sales_app.tests.test_add_spouse_356 import AddSpouseBase, make_fin, make_user
from sales_app.tests.test_spouse_prefill_381 import title_payload

T = title_spouse


def hh(spouse=("RILEY", "SAMPLE"), on_title=True):
    return T.TitleHousehold(
        client_on_title=on_title, spouse=T.TitleSpouse(*spouse) if spouse else None
    )


class TestTheRule(SimpleTestCase):
    """decide_sync on its own: every owner state against every title state."""

    def decide(self, household, stored="", owner=T.OWNER_NONE, previous=None):
        return T.decide_sync(
            household=household, previous=previous, stored=stored,
            client_first_name="QUINN", owner=owner,
        )

    def test_a_spouse_on_title_fills_a_blank(self):
        decision = self.decide(hh())
        self.assertEqual((decision.action, decision.value), (T.WRITE, "RILEY"))

    def test_a_spouse_on_title_replaces_the_clients_own_name(self):
        self.assertEqual(self.decide(hh(), stored="Quinn").action, T.WRITE)

    def test_a_value_nobody_has_touched_since_the_sync_is_replaced(self):
        # The stale imports the ticket is about.
        self.assertEqual(self.decide(hh(), stored="MORGAN").action, T.WRITE)

    def test_a_value_the_sync_wrote_follows_the_title(self):
        decision = self.decide(hh(("AVERY", "SAMPLE")), stored="RILEY", owner=T.OWNER_SYNC)
        self.assertEqual((decision.action, decision.value), (T.WRITE, "AVERY"))

    def test_a_rep_edit_stands_against_the_same_deed(self):
        decision = self.decide(hh(), stored="MORGAN", owner=T.OWNER_REP, previous=hh())
        self.assertEqual(decision.action, T.KEEP)

    def test_a_rep_edit_stands_when_there_was_no_earlier_deed(self):
        self.assertEqual(
            self.decide(hh(), stored="MORGAN", owner=T.OWNER_REP).action, T.KEEP
        )

    def test_a_new_deed_overrides_a_rep_edit(self):
        decision = self.decide(
            hh(("AVERY", "SAMPLE")), stored="MORGAN", owner=T.OWNER_REP, previous=hh()
        )
        self.assertEqual((decision.action, decision.value), (T.WRITE, "AVERY"))

    def test_a_re_spelled_owner_block_is_not_a_new_deed(self):
        decision = self.decide(
            hh(("riley", "sample")), stored="MORGAN", owner=T.OWNER_REP, previous=hh()
        )
        self.assertEqual(decision.action, T.KEEP)

    def test_a_rep_who_left_it_blank_does_not_block_the_title(self):
        self.assertEqual(self.decide(hh(), owner=T.OWNER_REP, previous=hh()).action, T.WRITE)

    def test_a_synced_spouse_is_cleared_when_the_title_drops_them(self):
        decision = self.decide(hh(spouse=None), stored="RILEY", owner=T.OWNER_SYNC)
        self.assertEqual(decision.action, T.CLEAR)

    def test_a_spouse_the_title_never_named_is_left_alone(self):
        # Plenty of spouses are not on title.
        for owner in (T.OWNER_NONE, T.OWNER_REP):
            with self.subTest(owner=owner):
                self.assertEqual(
                    self.decide(hh(spouse=None), stored="MORGAN", owner=owner).action,
                    T.KEEP,
                )

    def test_a_title_the_client_is_not_on_changes_nothing(self):
        for owner in (T.OWNER_NONE, T.OWNER_SYNC, T.OWNER_REP):
            with self.subTest(owner=owner):
                self.assertEqual(
                    self.decide(T.NOT_ON_TITLE, stored="RILEY", owner=owner).action, T.KEEP
                )

    def test_provenance_recorded_for_another_reason_is_not_ours_to_touch(self):
        self.assertEqual(self.decide(hh(), owner=T.OWNER_OTHER).action, T.KEEP)


class SyncBase(AddSpouseBase):
    """A client QUINN SAMPLE, owner1 on the recorded hit."""

    def setUp(self):
        super().setUp()
        self.quinn = make_user("QUINN", "SAMPLE", phone_number="+16195550111")
        self.fin = make_fin(self.quinn)

    def store(self, payload):
        store_property_record(self.quinn, payload)
        self.fin.refresh_from_db()
        return self.fin.wife_husband_names

    def row(self):
        return FieldProvenance.objects.filter(
            user_id=self.quinn.user_id, field_key=spouse_sync.FIELD_KEY
        ).first()

    def set_spouse(self, value):
        FinancialStatus.objects.filter(pk=self.fin.pk).update(wife_husband_names=value)


class TestStoringATitleSyncsSpouseName(SyncBase):
    def test_a_client_with_a_spouse_on_title(self):
        self.assertEqual(self.store(title_payload()), "RILEY")
        row = self.row()
        self.assertEqual(row.source, provenance.RECORD.key)
        self.assertEqual(row.financial_status_id, self.fin.pk)

    def test_the_profile_dot_says_sourced_from_the_record(self):
        self.store(title_payload())
        exceptions = provenance.exceptions_for(self.quinn.user_id, self.fin.pk)
        self.assertEqual(exceptions["spouseName"], provenance.RECORD)

    def test_a_client_with_no_spouse_on_title(self):
        self.set_spouse("MORGAN")
        self.assertEqual(self.store(title_payload(owner2=None)), "MORGAN")
        self.assertIsNone(self.row())

    def test_a_client_whose_title_owners_changed(self):
        self.store(title_payload())
        self.assertEqual(self.store(title_payload(owner2=("AVERY", "SAMPLE"))), "AVERY")
        # Then the co-owner comes off the title altogether.
        self.assertIsNone(self.store(title_payload(owner2=None)))
        self.assertIsNone(self.row())

    def test_a_title_the_client_is_not_on_changes_nothing(self):
        self.set_spouse("MORGAN")
        payload = title_payload(owner1=("HEBA", "BANDAR"), owner2=("SAMI", "BANDAR"))
        self.assertEqual(self.store(payload), "MORGAN")

    def test_a_not_found_or_failed_fetch_changes_nothing(self):
        self.store(title_payload())
        self.assertEqual(self.store({"data": {}}), "RILEY")  # not_found
        self.assertEqual(self.store(None), "RILEY")  # error

    def test_nothing_financial_is_written(self):
        figures = ("mortgage_overall_balance", "mortgage_monthly_payment",
                   "mortgage_current_rate", "home_market_value", "purchase_price")
        before = {f: getattr(self.fin, f) for f in figures}
        self.store(title_payload())
        self.assertEqual({f: getattr(self.fin, f) for f in figures}, before)

    def test_a_client_with_no_file_is_skipped(self):
        bare = make_user("QUINN", "SAMPLE", address="2 OTHER ST", phone_number="+16195550112")
        store_property_record(bare, title_payload())
        self.assertFalse(FieldProvenance.objects.filter(user_id=bare.user_id).exists())

    def test_a_fault_in_the_sync_does_not_lose_the_record(self):
        with patch(
            "sales_app.completeness.store.sync_spouse_from_title",
            side_effect=RuntimeError("boom"),
        ):
            record = store_property_record(self.quinn, title_payload())
        self.assertEqual(record.outcome, PropertyRecord.Outcome.HIT)
        self.assertTrue(PropertyRecord.objects.filter(user_id=self.quinn.user_id).exists())


class TestARepEditOutranksTheSameDeed(SyncBase):
    def save_spouse(self, value):
        response = self.client.post(
            f"/user/{self.quinn.user_id}/edit/save/",
            {"first_name": "QUINN", "last_name": "SAMPLE", "zip": "27332",
             "type": "VA", "spouse_name": value},
        )
        self.assertTrue(response.json()["success"], response.json())
        self.fin.refresh_from_db()

    def test_a_hand_edit_survives_a_re_fetch_of_the_same_deed(self):
        self.store(title_payload())
        self.save_spouse("MORGAN")
        self.assertEqual(self.row().note, spouse_sync.REP_NOTE)
        self.assertEqual(self.store(title_payload()), "MORGAN")

    def test_a_new_deed_replaces_the_hand_edit(self):
        self.store(title_payload())
        self.save_spouse("MORGAN")
        self.assertEqual(self.store(title_payload(owner2=("AVERY", "SAMPLE"))), "AVERY")
        self.assertEqual(self.row().note, spouse_sync.SYNC_NOTE)

    def test_saving_the_page_untouched_is_not_a_hand_edit(self):
        self.store(title_payload())
        self.save_spouse("RILEY")
        self.assertEqual(self.row().note, spouse_sync.SYNC_NOTE)

    def test_a_row_recorded_for_another_reason_is_left_alone(self):
        FieldProvenance.objects.create(
            user_id=self.quinn.user_id, field_key=spouse_sync.FIELD_KEY,
            source=provenance.FILE.key, note="something else",
        )
        self.save_spouse("MORGAN")
        self.assertEqual(self.row().note, "something else")
        self.assertEqual(self.store(title_payload()), "MORGAN")


class TestTheBackfill(SyncBase):
    def setUp(self):
        super().setUp()
        # Stored before the sync existed: the record is there, the name is not.
        PropertyRecord.objects.create(
            user_id=self.quinn.user_id, address_used="x",
            outcome=PropertyRecord.Outcome.HIT, payload=title_payload(),
        )
        self.set_spouse("Quinn")

    def run_command(self, *args):
        out = StringIO()
        call_command("sync_title_spouses", *args, stdout=out)
        self.fin.refresh_from_db()
        return out.getvalue()

    def test_a_dry_run_reports_and_writes_nothing(self):
        out = self.run_command("--dry-run", "--sample", "5")
        self.assertIn(f"user {self.quinn.user_id}: 'Quinn' -> 'RILEY'", out)
        self.assertEqual(self.fin.wife_husband_names, "Quinn")
        self.assertIsNone(self.row())

    def test_an_already_matching_name_is_counted_but_not_sampled(self):
        self.set_spouse("Riley")
        out = self.run_command("--dry-run", "--sample", "5")
        self.assertIn("already matches (marked as from the title)", out)
        self.assertNotIn(f"user {self.quinn.user_id}:", out)

    def test_a_run_writes_and_is_idempotent(self):
        self.run_command()
        self.assertEqual(self.fin.wife_husband_names, "RILEY")
        self.run_command()
        self.assertEqual(self.fin.wife_husband_names, "RILEY")
        self.assertEqual(
            FieldProvenance.objects.filter(user_id=self.quinn.user_id).count(), 1
        )


class TestOnlyTheFirstWordIsAFirstName(SimpleTestCase):
    """The first production dry run (2026-10-15) proposed 'Rebecca' ->
    'Rebecca A' and 'Diana' -> 'J': the vendor's first-name field carries
    middle names and initials, and link_households matches Spouse Name
    exactly against the partner's first name."""

    def spouse(self, first):
        payload = title_payload(owner2=(first, "SAMPLE"))
        return T.read_title_household(payload["data"], "QUINN", "SAMPLE").spouse

    def test_a_middle_initial_is_dropped(self):
        self.assertEqual(self.spouse("Rebecca A").first_name, "Rebecca")

    def test_a_middle_name_is_dropped(self):
        self.assertEqual(self.spouse("Pedro Ramon").first_name, "Pedro")

    def test_a_lone_initial_makes_neither_name_usable(self):
        # User 2160: owner 2 recorded as first 'J', last 'Diana' for the
        # spouse the same deed's buyers call 'Diana J Hyde'.
        for initial in ("J", "J."):
            with self.subTest(initial=initial):
                spouse = self.spouse(initial)
                self.assertIsNotNone(spouse)
                self.assertEqual((spouse.first_name, spouse.last_name), ("", ""))

    def test_an_initial_on_title_leaves_spouse_name_alone(self):
        household = T.TitleHousehold(client_on_title=True, spouse=T.TitleSpouse("", ""))
        for owner in (T.OWNER_NONE, T.OWNER_SYNC):
            with self.subTest(owner=owner):
                decision = T.decide_sync(
                    household=household, previous=None, stored="Diana",
                    client_first_name="QUINN", owner=owner,
                )
                self.assertEqual(decision.action, T.KEEP)


class TestAClientNamedTwiceOnTheDeed(SimpleTestCase):
    def test_a_co_owner_with_the_clients_first_name_is_not_written(self):
        household = T.TitleHousehold(
            client_on_title=True, spouse=T.TitleSpouse("Quinn", "CURRY")
        )
        for stored in ("Curry", None):
            with self.subTest(stored=stored):
                decision = T.decide_sync(
                    household=household, previous=None, stored=stored,
                    client_first_name="QUINN", owner=T.OWNER_NONE,
                )
                self.assertEqual(decision.action, T.KEEP)


class TestTheBackfillReport(SimpleTestCase):
    def describe(self, action, stored, value=None):
        return T.describe_change(T.SyncDecision(action, value=value), stored, "QUINN")

    def test_each_kind_of_write_is_named(self):
        self.assertEqual(self.describe(T.WRITE, None, "RILEY"), "fills a blank")
        self.assertEqual(self.describe(T.WRITE, "Riley", "RILEY"),
                         "already matches (marked as from the title)")
        self.assertEqual(self.describe(T.WRITE, "Quinn", "RILEY"), "replaces the client's own name")
        self.assertEqual(self.describe(T.WRITE, "MORGAN", "RILEY"), "changes the name")
        self.assertEqual(self.describe(T.CLEAR, "RILEY"), "clears a name the title no longer gives")


class TestTheSameNameKeepsItsSpelling(SyncBase):
    def test_a_matching_name_is_not_rewritten_but_is_marked(self):
        self.set_spouse("Riley")
        self.assertEqual(self.store(title_payload()), "Riley")
        self.assertEqual(self.row().source, provenance.RECORD.key)

    def test_a_middle_initial_on_title_does_not_change_the_name(self):
        self.set_spouse("Riley")
        self.assertEqual(self.store(title_payload(owner2=("RILEY C", "SAMPLE"))), "Riley")
