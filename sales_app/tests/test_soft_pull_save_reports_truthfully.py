"""The Save message must match what actually happened.

EXSTNGIMPL-366. Salvador filed this after Vanessa reported that completing a
task and clicking Save shows a failure, while the data is in fact saved --
"it reproduces on every file", and it kept being closed file by file because
it looked like a data problem on whichever client was in front of the rep.

What Vanessa actually hit is on the page, not the server. The success handler
stamps each newly created row with the id the server returns, reading them
from `newEntryRows` -- a const declared inside collectSoftPullSavePayload, a
different function. Reading it from saveAllChanges raises

    ReferenceError: newEntryRows is not defined

which landed in the catch that alerts "Error saving changes. Please try
again." It fires on every successful save, on every file, which is the
"platform-wide" in the title. That is JavaScript scope; it is verified by
running the real handler from both revisions, because asserting on template
text here would pass whether or not the page works.

These tests cover the server, which could tell the same lie by a second
route. None of the apply_* helpers opened a transaction, so every write was
committed by the time the view re-rendered the benefits panel for the
response -- and any exception from that render was caught by the same handler
that reports "Error saving entries". Re-rendering the panel for 300 sampled
client files raised nothing, so there is no evidence this one reached a rep;
it is closed so it cannot become the next file-by-file ticket.

The second half of these tests is the part worth keeping honest: a fix that
simply always reported success would satisfy the first half and be worse than
the bug.
"""

from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import FinancialStatus, SoftPullEntry, Users


@override_settings(SECURE_SSL_REDIRECT=False)
class SaveMessageMatchesRealityTests(TestCase):
    databases = ["default", "for_auth"]
    UID = 9366

    MANUAL_ROW = {
        "account_name": "TEST CREDIT UNION",
        "balance_amount": 12000,
        "payment_amount": 250,
        "category": "heloc",
        "flag_for_including": True,
        "source": "manual",
        "client_token": None,
    }

    def setUp(self):
        self.user = Users.objects.create(
            user_id=self.UID, first_name="Vanessa", last_name="Tester",
            address="1 Test St", zip_code="92101", city="San Diego", state="CA",
        )
        FinancialStatus.objects.create(
            user=self.user, level=1, created_at=date.today(),
            new_term_with_goodloan=360,
        )
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)
        rep = get_user_model().objects.create_user(username="rep366", password="pw12345!")
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        otp = patch("sales_app.middleware.devices_for_user", return_value=[device])
        otp.start()
        self.addCleanup(otp.stop)

    def _post(self, **body):
        payload = {"new_entries": [], "updated_entries": [], "deleted_entries": []}
        payload.update(body)
        return self.client.post(
            f"/user/{self.UID}/soft_pull/save/",
            payload,
            content_type="application/json",
        )

    def _rows(self):
        return SoftPullEntry.objects.filter(user_id=self.UID)


class ASavedSaveIsReportedAsSaved(SaveMessageMatchesRealityTests):
    """The reported bug: it worked, and the rep was told it did not."""

    def test_a_broken_benefits_panel_does_not_fail_the_save(self):
        with patch(
            "sales_app.views.render_to_string",
            side_effect=ValueError("benefits template blew up"),
        ):
            response = self._post(new_entries=[dict(self.MANUAL_ROW)])

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(
            body.get("success"),
            f"save committed but was reported as failed: {body.get('message')!r}",
        )

    def test_and_the_row_really_is_saved(self):
        """The half that makes the old message a lie."""
        with patch(
            "sales_app.views.render_to_string",
            side_effect=ValueError("benefits template blew up"),
        ):
            self._post(new_entries=[dict(self.MANUAL_ROW)])
        self.assertEqual(self._rows().count(), 1)

    def test_a_broken_financial_refresh_does_not_fail_the_save(self):
        """get_user_financial_data is the other half of the response work, and
        it is the one that varies by client file."""
        with patch(
            "sales_app.views.get_user_financial_data",
            side_effect=ZeroDivisionError("division by zero"),
        ):
            response = self._post(new_entries=[dict(self.MANUAL_ROW)])

        self.assertTrue(response.json().get("success"), response.json())
        self.assertEqual(self._rows().count(), 1)

    def test_the_page_is_told_the_panel_is_missing_rather_than_given_junk(self):
        with patch(
            "sales_app.views.get_user_financial_data",
            side_effect=ZeroDivisionError("division by zero"),
        ):
            body = self._post(new_entries=[dict(self.MANUAL_ROW)]).json()
        self.assertEqual(body.get("benefits_html"), "")

    def test_the_new_row_ids_still_come_back(self):
        """Without these the page re-files the row on the next Save
        (EXSTNGIMPL-341), so a render failure must not cost them."""
        with patch(
            "sales_app.views.render_to_string",
            side_effect=ValueError("boom"),
        ):
            body = self._post(new_entries=[dict(self.MANUAL_ROW)]).json()
        ids = body.get("created_entry_ids") or []
        self.assertEqual(len(ids), 1)
        self.assertEqual(ids[0], self._rows().get().id)


class ARealFailureIsStillReportedAsFailure(SaveMessageMatchesRealityTests):
    """The other half of the acceptance criteria. A fix that always says
    'saved' would pass the tests above and be worse than the bug."""

    def test_a_write_that_throws_is_reported_as_a_failure(self):
        with patch(
            "sales_app.views._apply_soft_pull_batch",
            side_effect=RuntimeError("database is on fire"),
        ):
            body = self._post(new_entries=[dict(self.MANUAL_ROW)]).json()

        self.assertFalse(body.get("success"), body)
        self.assertEqual(self._rows().count(), 0)

    def test_a_rejected_value_is_reported_as_a_failure(self):
        body = self._post(requested_cash_out="not-a-number").json()
        self.assertFalse(body.get("success"), body)
        self.assertIn("number", (body.get("message") or "").lower())

    def test_a_failure_part_way_through_leaves_nothing_behind(self):
        """The entries write comes first and used to commit on its own, so a
        later rejection reported failure over data that was already on disk --
        the same lie in the other direction. One transaction now covers both."""
        body = self._post(
            new_entries=[dict(self.MANUAL_ROW)],
            requested_cash_out="not-a-number",
        ).json()

        self.assertFalse(body.get("success"), body)
        self.assertEqual(
            self._rows().count(), 0,
            "the save was reported as failed but the entry was persisted",
        )


class TheOrdinaryPathStillWorks(SaveMessageMatchesRealityTests):
    def test_a_clean_save_succeeds_and_persists(self):
        body = self._post(new_entries=[dict(self.MANUAL_ROW)]).json()
        self.assertTrue(body.get("success"), body)
        self.assertEqual(self._rows().count(), 1)

    def test_a_clean_save_returns_the_panel(self):
        body = self._post(new_entries=[dict(self.MANUAL_ROW)]).json()
        self.assertTrue(body.get("benefits_html"))


class RollbackCoversEveryWriteTests(SaveMessageMatchesRealityTests):
    """Review feedback on EXSTNGIMPL-366.

    The transaction was only exercised through the cash-out rejection. The
    writes run in order -- entries, affordability, cash-out, home value -- and
    a rejection at any of them has to undo the ones before it, or the rep is
    told the save failed while part of it is on disk.
    """

    def _cash_out(self):
        return FinancialStatus.objects.get(user_id=self.UID).requested_cash_out

    def test_a_bad_home_value_rolls_back_the_entries(self):
        body = self._post(
            new_entries=[dict(self.MANUAL_ROW)],
            home_market_value="not-a-number",
        ).json()
        self.assertFalse(body.get("success"), body)
        self.assertEqual(self._rows().count(), 0)

    def test_a_negative_home_value_rolls_back_the_entries(self):
        body = self._post(
            new_entries=[dict(self.MANUAL_ROW)],
            home_market_value="-1",
        ).json()
        self.assertFalse(body.get("success"), body)
        self.assertEqual(self._rows().count(), 0)

    def test_a_later_rejection_undoes_an_earlier_accepted_write(self):
        """Cash-out is written before the home value. A home-value rejection
        has to take the cash-out with it, not leave it banked."""
        self.assertIsNone(self._cash_out())
        body = self._post(
            requested_cash_out="25000",
            home_market_value="not-a-number",
        ).json()
        self.assertFalse(body.get("success"), body)
        self.assertIsNone(
            self._cash_out(),
            "the save was reported as failed but the cash request was kept",
        )

    def test_a_rejected_affordability_write_rolls_back_the_entries(self):
        with patch(
            "sales_app.views.apply_soft_pull_affordability_updates",
            return_value=(False, "Affordability fields are not valid"),
        ):
            body = self._post(
                new_entries=[dict(self.MANUAL_ROW)],
                affordability={"monthly_income": "9000"},
            ).json()
        self.assertFalse(body.get("success"), body)
        self.assertEqual(self._rows().count(), 0)

    def test_an_exception_after_the_entries_rolls_them_back(self):
        with patch(
            "sales_app.views.apply_home_market_value",
            side_effect=RuntimeError("property write blew up"),
        ):
            body = self._post(
                new_entries=[dict(self.MANUAL_ROW)],
                home_market_value="750000",
            ).json()
        self.assertFalse(body.get("success"), body)
        self.assertEqual(self._rows().count(), 0)

    def test_everything_lands_together_when_nothing_is_rejected(self):
        """The control. Without it the tests above pass on a save that writes
        nothing at all."""
        body = self._post(
            new_entries=[dict(self.MANUAL_ROW)],
            requested_cash_out="25000",
            home_market_value="750000",
        ).json()
        self.assertTrue(body.get("success"), body)
        self.assertEqual(self._rows().count(), 1)
        self.assertEqual(int(self._cash_out()), 25000)


class TheResponseSaysWhetherTheFiguresAreCurrentTests(SaveMessageMatchesRealityTests):
    """Review feedback: an empty benefits_html is indistinguishable from
    'nothing to update', so the page kept showing stale numbers in silence."""

    def test_a_good_save_reports_the_panel_as_current(self):
        body = self._post(new_entries=[dict(self.MANUAL_ROW)]).json()
        self.assertTrue(body.get("benefits_refreshed"), body)

    def test_a_failed_render_reports_the_panel_as_stale(self):
        with patch(
            "sales_app.views.render_to_string",
            side_effect=ValueError("benefits template blew up"),
        ):
            body = self._post(new_entries=[dict(self.MANUAL_ROW)]).json()
        self.assertTrue(body.get("success"), body)
        self.assertIs(body.get("benefits_refreshed"), False)

    def test_a_failed_refresh_reports_the_panel_as_stale(self):
        with patch(
            "sales_app.views.get_user_financial_data",
            side_effect=ZeroDivisionError("division by zero"),
        ):
            body = self._post(new_entries=[dict(self.MANUAL_ROW)]).json()
        self.assertIs(body.get("benefits_refreshed"), False)
