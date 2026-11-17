"""Saving twice must not file the same manual row twice.

EXSTNGIMPL-341. jane reported that a client's soft-pull page and the household
page "show different numbers for the same people", with household 12192 as the
example. The household page is a read-only projection over the same
soft_pull_entries both pages read, so staleness was not the cause. The cause
was in one of the files:

    CATHERINE RICE (134542)   1ST UNITED SERVICES heloc $34,806   x1
    JASON RICE    (214441)   1ST UNITED SERVICES heloc $34,806   x3

Jason's three copies are source='manual', written at 20:53:31, 20:53:44 and
20:55:23 -- three Saves, two minutes apart, each inserting the same rows
again. They inflate his page by $99,862 against a joint account his spouse
records once.

Why only manual rows: the save endpoint upserts on client_token, so a
re-pulled vendor row refreshes in place. A manual row has no token, so the
only thing that can identify it on the next Save is its database id -- and the
page never learned it. The response carried no ids and the success handler
does not reload, so the element stayed id-less, was collected as NEW again,
and inserted a second time.

Book-wide before this fix: 96 duplicate groups, 53 clients, 98 surplus rows,
$777,726 of double-counted balance.

These tests drive the endpoint the way the page does -- save, then save the
same payload again -- because the bug only appears on the SECOND save and any
test that saves once passes against it.
"""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import FinancialStatus, SoftPullEntry, Users


# SECURE_SSL_REDIRECT is True in sales_app.settings, so every request the
# test client makes 301s to https:// before the view runs. Switch it off per
# module, the way the other endpoint tests do, rather than depending on being
# run with --settings=sales_app.settings_dev.
@override_settings(SECURE_SSL_REDIRECT=False)
class SavingTwiceTests(TestCase):
    databases = ["default", "for_auth"]
    UID = 9701

    def setUp(self):
        self.user = Users.objects.create(
            user_id=self.UID, first_name="Jason", last_name="Rice",
            address="1 Test St", zip_code="92101", city="San Diego", state="CA",
        )
        self.fs = FinancialStatus.objects.create(
            user=self.user, level=1, created_at=date.today(),
            new_term_with_goodloan=360,
        )
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)
        rep = get_user_model().objects.create_user(username="rep341", password="pw12345!")
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        otp = patch("sales_app.middleware.devices_for_user", return_value=[device])
        otp.start()
        self.addCleanup(otp.stop)

    MANUAL_ROW = {
        "account_name": "01 / 00160 1ST UNITED SERVICES",
        "balance_amount": 34806,
        "payment_amount": 350,
        "category": "heloc",
        "flag_for_including": True,
        "source": "manual",
        "client_token": None,
    }

    def _save(self, new_entries):
        response = self.client.post(
            f"/user/{self.UID}/soft_pull/save/",
            {"new_entries": new_entries, "updated_entries": [], "deleted_entries": []},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content[:300])
        payload = response.json()
        self.assertTrue(payload.get("success"), payload)
        return payload

    def test_one_save_files_one_row(self):
        self._save([dict(self.MANUAL_ROW)])
        self.assertEqual(SoftPullEntry.objects.filter(user_id=self.UID).count(), 1)

    def test_the_response_hands_back_the_new_row_id(self):
        """Without this the page has nothing to stamp, and the next Save
        collects the same element as new all over again."""
        payload = self._save([dict(self.MANUAL_ROW)])
        ids = payload.get("created_entry_ids")
        self.assertEqual(len(ids or []), 1, "one id per new_entries row")
        self.assertEqual(
            ids[0], SoftPullEntry.objects.get(user_id=self.UID).id
        )

    def test_the_ids_come_back_in_payload_order(self):
        """The page pairs ids to elements by index, so order is load-bearing."""
        rows = [
            dict(self.MANUAL_ROW, account_name="FIRST", balance_amount=100),
            dict(self.MANUAL_ROW, account_name="SECOND", balance_amount=200),
            dict(self.MANUAL_ROW, account_name="THIRD", balance_amount=300),
        ]
        ids = self._save(rows)["created_entry_ids"]
        self.assertEqual(len(ids), 3)
        saved = {e.id: e.lender for e in SoftPullEntry.objects.filter(user_id=self.UID)}
        self.assertEqual(
            [saved[i] for i in ids], ["FIRST", "SECOND", "THIRD"]
        )

    def test_saving_the_row_again_with_its_id_updates_instead_of_inserting(self):
        """What the page does once it has been given the id: the row moves from
        new_entries to updated_entries, and the second Save no longer inserts.
        This is the fix, expressed the way the page uses it."""
        entry_id = self._save([dict(self.MANUAL_ROW)])["created_entry_ids"][0]

        response = self.client.post(
            f"/user/{self.UID}/soft_pull/save/",
            {
                "new_entries": [],
                "updated_entries": [dict(self.MANUAL_ROW, id=entry_id,
                                         balance_amount=34900)],
                "deleted_entries": [],
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content[:300])

        rows = SoftPullEntry.objects.filter(user_id=self.UID)
        self.assertEqual(rows.count(), 1, "the second save must not insert")
        self.assertEqual(rows.first().balance_amount, Decimal("34900"))

    def test_a_vendor_row_was_never_at_risk(self):
        """Its client_token already made the second save an upsert -- which is
        why every duplicate in production was source='manual'."""
        vendor = dict(self.MANUAL_ROW, source=None, client_token="prefi_abc123")
        self._save([dict(vendor)])
        self._save([dict(vendor, balance_amount=999)])

        rows = SoftPullEntry.objects.filter(user_id=self.UID)
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.first().balance_amount, Decimal("999"))


@override_settings(SECURE_SSL_REDIRECT=False)
class ARejectedRowKeepsItsSlotTests(TestCase):
    """created_entry_ids is paired with the sent elements BY INDEX.

    A row the form rejects used to append nothing, so every id after it slid
    one place left and was stamped onto the wrong element. The element then
    carried another row's id, and the next Save sent it in updated_entries --
    overwriting that row with this one's figures. That is a worse outcome than
    the duplicate insert this list was added to prevent.
    """

    databases = ["default", "for_auth"]
    UID = 9702

    def setUp(self):
        self.user = Users.objects.create(
            user_id=self.UID, first_name="Pat", last_name="Reject",
            address="2 Test St", zip_code="92101", city="San Diego", state="CA",
        )
        self.fs = FinancialStatus.objects.create(
            user=self.user, level=1, created_at=date.today(),
            new_term_with_goodloan=360,
        )
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)
        rep = get_user_model().objects.create_user(
            username="rep341reject", password="pw12345!"
        )
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        otp = patch("sales_app.middleware.devices_for_user", return_value=[device])
        otp.start()
        self.addCleanup(otp.stop)

    # A negative balance is refused by SoftPullEntryForm.clean_balance_amount.
    REJECTED = {
        "account_name": "TYPO ROW",
        "balance_amount": -500,
        "payment_amount": 10,
        "category": "revolving",
        "flag_for_including": True,
        "source": "manual",
        "client_token": None,
    }
    ACCEPTED = {
        "account_name": "GOOD ROW",
        "balance_amount": 1200,
        "payment_amount": 60,
        "category": "revolving",
        "flag_for_including": True,
        "source": "manual",
        "client_token": None,
    }

    def _save(self, new_entries):
        response = self.client.post(
            f"/user/{self.UID}/soft_pull/save/",
            {"new_entries": new_entries, "updated_entries": [], "deleted_entries": []},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content[:300])
        return response.json()

    def test_the_rejected_row_holds_its_place_in_the_id_list(self):
        payload = self._save([dict(self.REJECTED), dict(self.ACCEPTED)])
        ids = payload["created_entry_ids"]

        self.assertEqual(len(ids), 2, "one slot per row sent, in payload order")
        self.assertIsNone(ids[0], "the rejected row contributes no id, but keeps its slot")
        self.assertIsNotNone(ids[1])

    def test_the_surviving_id_belongs_to_the_row_that_was_accepted(self):
        """The failure this guards is silent: the id is real and the stamp
        succeeds, it is just on the wrong element."""
        payload = self._save([dict(self.REJECTED), dict(self.ACCEPTED)])
        ids = payload["created_entry_ids"]

        entry = SoftPullEntry.objects.get(id=ids[1])
        self.assertEqual(entry.lender, "GOOD ROW")

    def test_only_the_accepted_row_was_written(self):
        self._save([dict(self.REJECTED), dict(self.ACCEPTED)])
        lenders = list(
            SoftPullEntry.objects.filter(user_id=self.UID).values_list(
                "lender", flat=True
            )
        )
        self.assertEqual(lenders, ["GOOD ROW"])
