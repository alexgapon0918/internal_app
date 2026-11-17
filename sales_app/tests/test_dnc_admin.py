"""The DNC admin screen: list, search, remove, restore (EXSTNGIMPL-265 item 3).

Removal is the dangerous direction. Putting someone on this list protects them;
taking them off reopens a TCPA-protected human to being called again. So the
tests that matter most here are not the happy paths -- they are:

  * a blank reason writes nothing (the audit is the point of the feature),
  * a second remove cannot overwrite the first remover and reason,
  * restore really does put the row back into active(), because a silent
    failure there leaves someone exposed while the screen says protected,
  * and a user WITHOUT the permission gets 403.

That last one is the one that fake-passes. Superusers bypass permission checks
entirely, so clicking through as a superuser proves the page renders and
proves nothing whatsoever about the gate. EXSTNGIMPL-322's gate has still
never been exercised by a non-superuser, and this project's notes once recorded
"403s for everyone" about it, which was wrong for exactly that reason. Every
gate test here therefore builds a plain InternalUser holding no permissions.
"""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.dnc import remove_from_blacklist, restore_to_blacklist
from sales_app.models import DncBlacklist

AuthUser = get_user_model()


def make_row(**overrides):
    """A blacklist row that satisfies dnc_blacklist_has_a_usable_key."""
    fields = {
        "first_name": "Joshua",
        "last_name": "Barrington",
        "phone_normalized": "6143062213",
        "phone_raw": "614-306-2213",
        "reason": DncBlacklist.Reason.BULK_IMPORT,
        "added_by": "zaur",
    }
    fields.update(overrides)
    return DncBlacklist.objects.create(**fields)


class RemoveFromBlacklistTests(TestCase):
    databases = ["default", "for_auth"]

    def test_remove_writes_the_audit_fields(self):
        row = make_row()
        self.assertTrue(
            remove_from_blacklist(
                row.id, removed_by="zaur", removal_reason="wrong number"
            )
        )

        row.refresh_from_db()
        self.assertIsNotNone(row.removed_at)
        self.assertEqual(row.removed_by, "zaur")
        self.assertEqual(row.removal_reason, "wrong number")

    def test_a_removed_row_leaves_active(self):
        """active() is what the pipeline's b1 export selects on."""
        row = make_row()
        remove_from_blacklist(row.id, removed_by="zaur", removal_reason="x")
        self.assertFalse(DncBlacklist.objects.active().filter(id=row.id).exists())

    def test_a_second_remove_preserves_the_first_audit_record(self):
        """The first remover and reason ARE the audit trail. Never overwrite.

        This is the double-submit case: two clicks, or a click and a reload.
        A fetch-modify-save would silently replace who did it and why.
        """
        row = make_row()
        remove_from_blacklist(row.id, removed_by="jane", removal_reason="first")
        first_at = DncBlacklist.objects.get(id=row.id).removed_at

        self.assertFalse(
            remove_from_blacklist(
                row.id, removed_by="salvador", removal_reason="second"
            )
        )

        row.refresh_from_db()
        self.assertEqual(row.removed_by, "jane")
        self.assertEqual(row.removal_reason, "first")
        self.assertEqual(row.removed_at, first_at)

    def test_remove_returns_false_for_an_unknown_id(self):
        """A conditional update cannot tell "no row" from "already removed".

        Both return 0. The VIEW is what distinguishes them, via
        get_object_or_404 before calling this helper -- see Task 5.
        """
        self.assertFalse(
            remove_from_blacklist(99999999, removed_by="zaur", removal_reason="x")
        )

    def test_remove_writes_a_log_entry(self):
        """Salvador asked for "a required reason and a log entry" (comment 17405).

        The DB columns are the primary audit, but they live on a mutable row.
        A log line is append-only and survives anything later done to that row.
        """
        row = make_row()
        with self.assertLogs("sales_app.dnc", level="INFO") as captured:
            remove_from_blacklist(
                row.id, removed_by="zaur", removal_reason="wrong number"
            )
        joined = " ".join(captured.output)
        self.assertIn(str(row.id), joined)
        self.assertIn("zaur", joined)
        self.assertIn("wrong number", joined)


class RestoreToBlacklistTests(TestCase):
    databases = ["default", "for_auth"]

    def test_restore_reactivates_but_keeps_the_removal_record(self):
        """A restore undoes the suppression, not the history.

        Until 2026-10-01 this cleared all three fields, leaving the row
        byte-for-byte identical to one that was never removed -- so a removal
        could be erased from the audit by one click, with no reason and no
        confirmation. EXSTNGIMPL-265 exists to stop records of this kind being
        lost, so the removal record now outlives the restore.
        """
        row = make_row()
        remove_from_blacklist(row.id, removed_by="zaur", removal_reason="oops")

        self.assertTrue(restore_to_blacklist(row.id, restored_by="salvador"))

        row.refresh_from_db()
        self.assertIsNone(row.removed_at)
        self.assertEqual(row.removed_by, "zaur")
        self.assertEqual(row.removal_reason, "oops")
        # Suppression keys on removed_at alone -- active() and the pipeline's
        # b1 export both filter on it -- so the row suppresses again.
        self.assertTrue(DncBlacklist.objects.active().filter(id=row.id).exists())

    def test_restoring_an_active_row_does_nothing(self):
        row = make_row()
        self.assertFalse(restore_to_blacklist(row.id, restored_by="zaur"))
        row.refresh_from_db()
        self.assertIsNone(row.removed_at)

    def test_restore_returns_false_for_an_unknown_id(self):
        self.assertFalse(restore_to_blacklist(99999999, restored_by="zaur"))

    def test_restore_writes_a_log_entry_naming_the_restorer(self):
        """restored_by has no column, so the log is the only record of it."""
        row = make_row()
        remove_from_blacklist(row.id, removed_by="zaur", removal_reason="oops")

        with self.assertLogs("sales_app.dnc", level="INFO") as captured:
            restore_to_blacklist(row.id, restored_by="salvador")
        joined = " ".join(captured.output)
        self.assertIn(str(row.id), joined)
        self.assertIn("salvador", joined)


@override_settings(SECURE_SSL_REDIRECT=False)
class DncScreenTestCase(TestCase):
    """Shared scaffolding: an admin holding can_manage_dnc, logged in past 2FA."""

    databases = ["default", "for_auth"]

    @classmethod
    def setUpTestData(cls):
        cls.admin = AuthUser.objects.create_user(
            username="dncadmin",
            password="TestPass123!@#",
            email="dncadmin@example.com",
        )
        cls.admin.user_permissions.add(
            Permission.objects.get(codename="can_manage_dnc")
        )

    def setUp(self):
        self.client = Client()

    def _login(self, user):
        with patch("auth_app.signals.DEBUG", True):
            device = TOTPDevice.objects.create(
                user=user, name="default", confirmed=True
            )
            self.client.force_login(user)
        return device

    def _get(self, user=None, **params):
        user = user or self.admin
        device = self._login(user)
        with patch("sales_app.middleware.devices_for_user", return_value=[device]):
            return self.client.get(reverse("dnc_list"), params)

    def _post(self, url_name, row_id, data=None, user=None):
        user = user or self.admin
        device = self._login(user)
        with patch("sales_app.middleware.devices_for_user", return_value=[device]):
            return self.client.post(reverse(url_name, args=[row_id]), data or {})


class DncListViewTests(DncScreenTestCase):
    def test_the_list_shows_an_active_row(self):
        """Spec test 1."""
        make_row(first_name="Joshua", last_name="Barrington")
        response = self._get()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Barrington")

    def test_a_removed_row_is_not_in_the_active_section(self):
        """Spec test 2. Separated by context key, not by reading the HTML."""
        active = make_row(first_name="John", last_name="Rodier")
        removed = make_row(
            first_name="Joshua", last_name="Barrington", phone_normalized="6143062213"
        )
        remove_from_blacklist(removed.id, removed_by="zaur", removal_reason="oops")

        response = self._get()
        active_ids = [r.id for r in response.context["active_rows"]]
        removed_ids = [r.id for r in response.context["removed_rows"]]
        self.assertEqual(active_ids, [active.id])
        self.assertEqual(removed_ids, [removed.id])

    def test_a_restored_row_shows_that_it_was_once_removed(self):
        """The audit survives a restore, so the screen has to show it.

        Otherwise "preserve the audit" is true in the database and invisible
        to the only people who would act on it.
        """
        row = make_row(first_name="Joshua", last_name="Barrington")
        remove_from_blacklist(
            row.id, removed_by="zaur", removal_reason="misreported by vendor 7f3a"
        )
        restore_to_blacklist(row.id, restored_by="salvador")

        response = self._get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual([r.id for r in response.context["active_rows"]], [row.id])
        # Assert the badge's own title, not just the reason text. An earlier
        # version of this test asserted assertContains(response, "wrong
        # number") and passed BEFORE the badge existed, because the remove
        # modal's placeholder reads "e.g. wrong number reported, added in
        # error" -- it was matching unrelated markup and could never have
        # failed. The reason string here is deliberately one no template
        # literal can contain.
        self.assertContains(
            response,
            "Previously taken off the list by zaur: misreported by vendor 7f3a",
        )

    def test_a_row_never_removed_shows_no_history_marker(self):
        """Negative control for the test above.

        Without this, a badge rendered unconditionally on every active row
        would satisfy that test while being wrong.
        """
        make_row(first_name="John", last_name="Rodier")

        response = self._get()
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Previously taken off the list")


class DncSearchTests(DncScreenTestCase):
    def setUp(self):
        super().setUp()
        self.barrington = make_row(
            first_name="Joshua",
            last_name="Barrington",
            phone_normalized="6143062213",
            phone_raw="614-306-2213",
        )
        self.rodier = make_row(
            first_name="John",
            last_name="Rodier",
            phone_normalized="4075927660",
            phone_raw="+14075927660",
            email="rodierjc@nrtc.net",
            zip_code="32757",
        )

    def _ids(self, **params):
        response = self._get(**params)
        self.assertEqual(response.status_code, 200)
        return {r.id for r in response.context["active_rows"]}

    def test_search_by_surname(self):
        """Spec test 3."""
        self.assertEqual(self._ids(q="barring"), {self.barrington.id})

    def test_search_by_a_formatted_phone(self):
        """Spec test 4. The box gets 614-306-2213; the column holds 6143062213."""
        self.assertEqual(self._ids(q="614-306-2213"), {self.barrington.id})

    def test_search_by_email(self):
        """Spec test 5."""
        self.assertEqual(self._ids(q="rodierjc@nrtc.net"), {self.rodier.id})

    def test_an_empty_search_returns_everything(self):
        self.assertEqual(self._ids(), {self.barrington.id, self.rodier.id})

    def test_a_partial_phone_still_matches(self):
        """normalize_phone would return None for this and match nothing."""
        self.assertEqual(self._ids(q="614"), {self.barrington.id})

    def test_search_by_the_full_name_as_displayed(self):
        """The Name column renders "Joshua Barrington"; pasting it back must work.

        Probed against a live server before this fix: 0 rows, with the page
        saying "Nobody on the list matches". On a compliance screen that reads
        as "this person is not suppressed".
        """
        self.assertEqual(self._ids(q="Joshua Barrington"), {self.barrington.id})

    def test_search_by_the_full_name_reversed(self):
        """Admins also type surname-first."""
        self.assertEqual(self._ids(q="Barrington Joshua"), {self.barrington.id})

    def test_a_full_name_does_not_match_a_different_person(self):
        """The tokens must AND. Negative control for the two tests above.

        "Joshua Rodier" is nobody. If the tokens OR'd instead, this would
        match both rows and the two passing tests above would be meaningless.
        """
        self.assertEqual(self._ids(q="Joshua Rodier"), set())

    def test_search_by_an_e164_phone_as_displayed(self):
        """The Phone column renders phone_raw, which in production is E.164.

        The real John Rodier row carries "+14075927660". The column holds ten
        digits, so the leading 1 has to be dropped or the screen prints a
        value that finds nothing when pasted back into its own search box.
        """
        self.assertEqual(self._ids(q="+14075927660"), {self.rodier.id})

    def test_search_by_an_eleven_digit_phone_without_the_plus(self):
        self.assertEqual(self._ids(q="14075927660"), {self.rodier.id})

    def test_a_stray_digit_in_an_email_is_not_a_phone_search(self):
        """digits="2" must not OR in every row whose phone contains a 2.

        Over-match in the other direction: harmless at two rows, wrong at
        scale, and the client search at views.py:349 already guards this way.
        """
        self.rodier.email = "john2@example.com"
        self.rodier.save(update_fields=["email"])
        self.assertEqual(self._ids(q="john2@example.com"), {self.rodier.id})

    def test_search_by_a_spaced_e164_phone(self):
        """A digit-ratio guard missed this: "+1 " plus separators sank the ratio.

        A phone contains no letters, which is a cleaner signal than counting
        digits against punctuation.
        """
        self.assertEqual(self._ids(q="+1 614 306 2213"), {self.barrington.id})

    def test_search_by_a_fully_formatted_e164_phone(self):
        self.assertEqual(self._ids(q="+1 (614) 306-2213"), {self.barrington.id})

    def test_the_search_also_covers_the_removed_section(self):
        """Documented in the view docstring and the spec, previously untested.

        "Removed last Tuesday by Salvador" is half the answers an admin needs,
        so hiding removed rows from the search would make the audit trail
        unsearchable. A refactor inserting .active() before the filter would
        break this silently.
        """
        remove_from_blacklist(
            self.barrington.id, removed_by="zaur", removal_reason="oops"
        )
        response = self._get(q="Barrington")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([r.id for r in response.context["active_rows"]], [])
        self.assertEqual(
            [r.id for r in response.context["removed_rows"]], [self.barrington.id]
        )


class DncRemoveViewTests(DncScreenTestCase):
    def test_remove_writes_the_audit_fields(self):
        """Spec test 6."""
        row = make_row()
        response = self._post("dnc_remove", row.id, {"reason": "wrong number"})
        self.assertEqual(response.status_code, 302)

        row.refresh_from_db()
        self.assertIsNotNone(row.removed_at)
        self.assertEqual(row.removed_by, "dncadmin")
        self.assertEqual(row.removal_reason, "wrong number")

    def test_a_blank_reason_writes_nothing(self):
        """Spec test 7. Server-side; the HTML `required` is not the guard.

        A POST that skips the form -- curl, a stale tab, a script -- must be
        refused too, or the audit column is blank for exactly the removals
        nobody watched happen.
        """
        row = make_row()
        response = self._post("dnc_remove", row.id, {"reason": "   "})
        self.assertEqual(response.status_code, 302)

        row.refresh_from_db()
        self.assertIsNone(row.removed_at)
        self.assertEqual(row.removal_reason, "")

    def test_a_missing_reason_field_writes_nothing(self):
        row = make_row()
        self._post("dnc_remove", row.id, {})
        row.refresh_from_db()
        self.assertIsNone(row.removed_at)

    def test_a_second_remove_preserves_the_first_audit_record(self):
        """Spec test 8, through the view this time."""
        row = make_row()
        self._post("dnc_remove", row.id, {"reason": "first"})
        first_at = DncBlacklist.objects.get(id=row.id).removed_at

        self._post("dnc_remove", row.id, {"reason": "second"})

        row.refresh_from_db()
        self.assertEqual(row.removal_reason, "first")
        self.assertEqual(row.removed_at, first_at)

    def test_an_unknown_row_is_a_404(self):
        response = self._post("dnc_remove", 99999999, {"reason": "x"})
        self.assertEqual(response.status_code, 404)

    def test_get_is_not_allowed(self):
        row = make_row()
        device = self._login(self.admin)
        with patch("sales_app.middleware.devices_for_user", return_value=[device]):
            response = self.client.get(reverse("dnc_remove", args=[row.id]))
        self.assertEqual(response.status_code, 405)


class DncRestoreViewTests(DncScreenTestCase):
    def test_restore_puts_the_row_back_and_keeps_the_record(self):
        """Spec test 9, through the view."""
        row = make_row()
        self._post("dnc_remove", row.id, {"reason": "added in error"})

        response = self._post("dnc_restore", row.id)
        self.assertEqual(response.status_code, 302)

        row.refresh_from_db()
        self.assertIsNone(row.removed_at)
        self.assertEqual(row.removed_by, "dncadmin")
        self.assertEqual(row.removal_reason, "added in error")
        self.assertTrue(DncBlacklist.objects.active().filter(id=row.id).exists())

    def test_restoring_an_active_row_changes_nothing(self):
        row = make_row()
        self._post("dnc_restore", row.id)
        row.refresh_from_db()
        self.assertIsNone(row.removed_at)

    def test_an_unknown_row_is_a_404(self):
        response = self._post("dnc_restore", 99999999)
        self.assertEqual(response.status_code, 404)


@override_settings(SECURE_SSL_REDIRECT=False)
class DncPermissionGateTests(TestCase):
    """Spec test 10. A plain user, holding nothing, must be refused.

    SUPERUSERS BYPASS PERMISSION CHECKS ENTIRELY. Clicking through this screen
    as a superuser -- which is what the developer's own account is -- proves the
    page renders and proves nothing whatsoever about the gate. So this class
    deliberately does NOT reuse DncScreenTestCase: it builds a user with no
    permissions at all, and a second one who IS a superuser, to show the two
    answers differ.
    """

    databases = ["default", "for_auth"]

    @classmethod
    def setUpTestData(cls):
        cls.nobody = AuthUser.objects.create_user(
            username="dncnobody",
            password="TestPass123!@#",
            email="dncnobody@example.com",
        )
        cls.superuser = AuthUser.objects.create_superuser(
            username="dncsuper",
            password="TestPass123!@#",
            email="dncsuper@example.com",
        )

    def setUp(self):
        self.client = Client()

    def _get_as(self, user):
        with patch("auth_app.signals.DEBUG", True):
            device = TOTPDevice.objects.create(
                user=user, name="default", confirmed=True
            )
            self.client.force_login(user)
        with patch("sales_app.middleware.devices_for_user", return_value=[device]):
            return self.client.get(reverse("dnc_list"))

    def test_a_user_without_the_permission_is_refused(self):
        self.assertFalse(self.nobody.has_perm("auth_app.can_manage_dnc"))
        self.assertEqual(self._get_as(self.nobody).status_code, 403)

    def test_the_remove_endpoint_is_gated_too(self):
        """The page link being hidden is not a gate. The endpoint is."""
        row = make_row()
        with patch("auth_app.signals.DEBUG", True):
            device = TOTPDevice.objects.create(
                user=self.nobody, name="default", confirmed=True
            )
            self.client.force_login(self.nobody)
        with patch("sales_app.middleware.devices_for_user", return_value=[device]):
            response = self.client.post(
                reverse("dnc_remove", args=[row.id]), {"reason": "sneaking in"}
            )
        self.assertEqual(response.status_code, 403)
        row.refresh_from_db()
        self.assertIsNone(row.removed_at)

    def test_a_superuser_gets_in_without_the_permission_granted(self):
        """Not a feature request -- a warning, pinned so nobody is misled.

        This is exactly why test_a_user_without_the_permission_is_refused
        cannot be replaced by a click-through.
        """
        self.assertEqual(self._get_as(self.superuser).status_code, 200)
