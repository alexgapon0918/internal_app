"""Editing a client must read and write the same financial_status row.

EXSTNGIMPL-325, categories A5 and A4. They are one change: A5 fixes the save,
A4 fixes the read the save has to agree with, and shipping either alone leaves
a rep looking at one row and saving another.

A5. ``save_user_edit_view`` did ``FinancialStatus.objects.get_or_create(
user=user)``. Measured against production 2026-09-10: **3,271 clients carry
more than one financial_status row** (6,874 rows between them, up to 5 on a
single client), and get_or_create raises MultipleObjectsReturned for every one
of them. The view's ``except Exception`` turns that into a generic "an error
occurred" toast, so the rep's whole edit is lost with nothing naming the cause.

A4. Three reads used ``user.financialstatus_set.first()``. FinancialStatus
declares no Meta ordering, so ``.first()`` falls back to ``order_by('pk')``
and returns the LOWEST id -- the oldest row. For all 3,271 multi-row clients
the oldest row and the newest row are different rows. Owner decision
2026-08-17, restated 2026-08-18: "it must show new data." The profile page
already moved (test_profile_row_selection); the edit form and the two bulk-PDF
workers had not.

``latest_financial_status`` is the canonical implementation of that decision
and carries the reasoning for the created_at rule and its same-day tiebreak.

Real ORM against isa_test_db -- FinancialStatus is managed=False but the table
exists there. See test_completeness_selection.py's module docstring.
"""

import datetime
import re
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.completeness.selection import latest_financial_status
from sales_app.client_types import (
    LEVEL_DSCR,
    LEVEL_FHA,
    PORTAL_TYPE_CHOICES,
    type_field_to_level,
)
from sales_app.models import FinancialStatus, Users


# sales_app.settings sets SECURE_SSL_REDIRECT, so every request the test
# client makes 301s to https:// before the view runs -- the JSON endpoints
# here then return the redirect's HTML and .json() raises. Every class in
# this module inherits from here, so the override belongs on the base.
@override_settings(SECURE_SSL_REDIRECT=False)
class SignedInRepTestCase(TestCase):
    """A logged-in rep, the way test_heloc_balance_edit sets one up.

    log_user_login writes a NOT-NULL ip_address on every user_logged_in and
    force_login builds a request with no REMOTE_ADDR; the signal binds DEBUG
    at import, so the constant is patched rather than the setting.
    """

    databases = ["default", "for_auth"]

    def sign_in(self):
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)

        rep = get_user_model().objects.create_user(username="rep", password="pw12345!")
        self.client.force_login(rep)

        device = TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
        otp_patch = patch("sales_app.middleware.devices_for_user", return_value=[device])
        otp_patch.start()
        self.addCleanup(otp_patch.stop)


class MultiRowClientEditTests(SignedInRepTestCase):
    """A client with three financial_status rows, the shape production has."""

    UID = 9401

    def setUp(self):
        self.sign_in()
        Users.objects.create(
            user_id=self.UID,
            first_name="Multi",
            last_name="Row9401",
            address="1 Test St",
            zip_code="92101",
            city="San Diego",
            state="CA",
            email="test9401@example.com",
            phone_number="6195550401",
        )
        # Created oldest-first, so id order and date order agree here and
        # .first() would have returned self.oldest.
        self.oldest = self._row(datetime.date(2023, 5, 4), "OLDEST LENDER", 1)
        self.middle = self._row(datetime.date(2024, 11, 30), "MIDDLE LENDER", 3)
        self.newest = self._row(datetime.date(2026, 2, 17), "NEWEST LENDER", 5)

    def _row(self, created_at, lender, level):
        return FinancialStatus.objects.create(
            user_id=self.UID,
            created_at=created_at,
            new_term_with_goodloan=360,
            level=level,
            lender=lender,
            home_market_value=Decimal("400000.00"),
        )

    def _post(self, **extra):
        data = {
            "first_name": "Multi",
            "last_name": "Row9401",
            "zip": "92101",
            "type": "Conventional",
        }
        data.update(extra)
        return self.client.post(f"/user/{self.UID}/edit/save/", data)

    def test_the_fixture_is_the_case_that_used_to_crash(self):
        # If this ever drops to one row the tests below stop testing anything.
        self.assertEqual(FinancialStatus.objects.filter(user_id=self.UID).count(), 3)
        with self.assertRaises(FinancialStatus.MultipleObjectsReturned):
            FinancialStatus.objects.get_or_create(user_id=self.UID)

    def test_saving_an_edit_does_not_error(self):
        response = self._post(lender="EDITED BY REP")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"], response.json())

    def test_the_edit_lands_on_the_newest_row(self):
        self._post(lender="EDITED BY REP")
        self.newest.refresh_from_db()
        self.assertEqual(self.newest.lender, "EDITED BY REP")

    def test_the_older_rows_are_left_alone(self):
        self._post(lender="EDITED BY REP")
        self.oldest.refresh_from_db()
        self.middle.refresh_from_db()
        self.assertEqual(self.oldest.lender, "OLDEST LENDER")
        self.assertEqual(self.middle.lender, "MIDDLE LENDER")

    def test_no_fourth_row_is_invented(self):
        # get_or_create's other failure mode: quietly adding a row per save.
        self._post(lender="EDITED BY REP")
        self.assertEqual(FinancialStatus.objects.filter(user_id=self.UID).count(), 3)

    def test_the_edit_form_reads_the_row_the_save_writes(self):
        # The whole point of pairing A4 with A5. Whatever the form shows is
        # what the next save overwrites.
        self.client.get(f"/user/{self.UID}/edit/")
        shown = latest_financial_status(Users.objects.get(pk=self.UID))
        self._post(lender="EDITED BY REP")
        shown.refresh_from_db()
        self.assertEqual(shown.lender, "EDITED BY REP")

    def test_the_form_renders_the_newest_rows_values(self):
        # Not just the row the SAVE resolves -- the values a rep actually
        # sees. user_edit.html read user.financialstatus_set.first (the
        # OLDEST row) in 40 places. With the save writing the newest row,
        # opening this page and pressing save would have copied the oldest
        # row's 39 financial fields onto the newest one.
        #
        # Asserted on the bare field names, not on the page text: the page
        # also carries a hidden .old-version block whose formset renders ALL
        # three rows, under prefixed names (financialstatus_set-N-lender)
        # that save_user_edit_view does not read.
        html = self.client.get(f"/user/{self.UID}/edit/").content.decode()
        self.assertIn('name="lender" value="NEWEST LENDER"', html)
        self.assertNotIn('name="lender" value="OLDEST LENDER"', html)
        self.assertNotIn('name="lender" value="MIDDLE LENDER"', html)

    def test_pressing_save_without_touching_anything_is_a_no_op(self):
        # The regression that mattered: render the form, post exactly what it
        # rendered, and the newest row must come back unchanged.
        before = {
            f.name: getattr(self.newest, f.name)
            for f in FinancialStatus._meta.fields
            # cached_monthly_savings is derived: a post_save signal
            # recomputes it on every write, so it moves whatever the form did.
            if f.name not in ("financial_status_id", "user",
                              "cached_monthly_savings")
        }
        html = self.client.get(f"/user/{self.UID}/edit/").content.decode()
        posted = {
            name: value
            for name, value in re.findall(
                r'name="([a-z_0-9]+)"[^>]*value="([^"]*)"', html
            )
        }
        posted.update({"first_name": "Multi", "last_name": "Row9401",
                       "zip": "92101", "type": "DSCR"})
        self.client.post(f"/user/{self.UID}/edit/save/", posted)

        self.newest.refresh_from_db()
        changed = {
            name: (was, getattr(self.newest, name))
            for name, was in before.items()
            if getattr(self.newest, name) != was
        }
        self.assertEqual(changed, {}, f"a no-op save changed {list(changed)}")

    def _post_the_rendered_form(self, **changes):
        html = self.client.get(f"/user/{self.UID}/edit/").content.decode()
        posted = {
            name: value
            for name, value in re.findall(
                r'name="([a-z_0-9]+)"[^>]*value="([^"]*)"', html
            )
        }
        posted.update({"first_name": "Multi", "last_name": "Row9401",
                       "zip": "92101", "type": "DSCR"})
        posted.update(changes)
        return self.client.post(f"/user/{self.UID}/edit/save/", posted)

    def test_a_no_op_save_does_not_mark_the_home_value_hand_typed(self):
        """The form re-posts every field it rendered, so a save that touches
        nothing posts the vendor's own AVM figure straight back. Stamping it
        manual there outranks the AVM from then on, and the client's home value
        silently stops tracking Pre-Fi refreshes."""
        from sales_app.services import MANUAL_SOURCE

        self._post_the_rendered_form()
        self.newest.refresh_from_db()
        self.assertNotEqual(self.newest.home_market_value_source, MANUAL_SOURCE)

    def test_a_home_value_the_rep_actually_changed_is_still_marked(self):
        """The other half. Without the marker the write lands in the column and
        every figure keeps using the vendor's number -- the edit looks saved and
        changes nothing."""
        from sales_app.services import MANUAL_SOURCE

        was = self.newest.home_market_value
        self._post_the_rendered_form(home_market_value="987654")

        self.newest.refresh_from_db()
        self.assertNotEqual(self.newest.home_market_value, was)
        self.assertEqual(float(self.newest.home_market_value), 987654.0)
        self.assertEqual(self.newest.home_market_value_source, MANUAL_SOURCE)


class TheLevelIsNotRewrittenOnSaveTests(SignedInRepTestCase):
    """Saving an edit must not change the client's product behind the rep.

    EXSTNGIMPL-325 item 6. The edit form's Type selector opens with a blank
    "Select Type" and marks nothing selected when the client's stored level
    has no portal type. The form posts an empty string, and the save ran it
    through type_field_to_level -- which substitutes a default for anything it
    cannot read. So pressing Save re-filed the client as whatever that default
    was, on every save, whether or not the rep touched the dropdown.

    Zaur, 2026-09-14: "In scope, fix it here, but it is conventional now, not
    cash out." EXSTNGIMPL-337 moved the default from cash-out to Conventional;
    the defect is the rewrite, not the value it lands on, so these tests assert
    the stored level SURVIVES rather than naming either one.

    Adjacent to the level oscillation Zaur reported earlier on the ticket
    (Derrick Dortch, 3 -> 6 -> 3 across two days on one unchanged row).
    """

    UID = 9404

    def setUp(self):
        self.sign_in()
        Users.objects.create(
            user_id=self.UID, first_name="Level", last_name="Keep9404",
            address="4 Test St", zip_code="92101", city="San Diego", state="CA",
            email="test9404@example.com", phone_number="6195550404",
        )
        self.fs = FinancialStatus.objects.create(
            user_id=self.UID, created_at=datetime.date(2025, 6, 1),
            new_term_with_goodloan=360, level=LEVEL_DSCR, lender="KEEP ME",
        )

    def _post(self, **extra):
        data = {"first_name": "Level", "last_name": "Keep9404", "zip": "92101"}
        data.update(extra)
        return self.client.post(f"/user/{self.UID}/edit/save/", data)

    def test_a_blank_type_leaves_the_level_alone(self):
        """What the form actually posts for a client whose level has no portal
        type -- DSCR here. This is the bug, in the shape it occurs."""
        response = self._post(type="")
        self.assertTrue(response.json()["success"], response.json())
        self.fs.refresh_from_db()
        self.assertEqual(self.fs.level, LEVEL_DSCR)

    def test_an_absent_type_field_leaves_the_level_alone(self):
        self._post()
        self.fs.refresh_from_db()
        self.assertEqual(self.fs.level, LEVEL_DSCR)

    def test_an_unrecognised_type_leaves_the_level_alone(self):
        """Garbage is not a choice either. Treating it as one is the same
        silent rewrite wearing a different value."""
        self._post(type="NOT-A-REAL-TYPE")
        self.fs.refresh_from_db()
        self.assertEqual(self.fs.level, LEVEL_DSCR)

    def test_the_rest_of_the_edit_still_saves(self):
        """The level is preserved, not the whole save abandoned."""
        self._post(type="", lender="EDITED BY REP")
        self.fs.refresh_from_db()
        self.assertEqual(self.fs.lender, "EDITED BY REP")
        self.assertEqual(self.fs.level, LEVEL_DSCR)

    def test_a_real_choice_still_changes_the_level(self):
        """The other half: the dropdown must still work. A fix that froze the
        level would pass every test above."""
        self._post(type="FHA")
        self.fs.refresh_from_db()
        self.assertEqual(self.fs.level, LEVEL_FHA)

    def test_every_picker_value_can_still_be_chosen(self):
        for value, _ in PORTAL_TYPE_CHOICES:
            with self.subTest(value=value):
                self._post(type=value)
                self.fs.refresh_from_db()
                self.assertEqual(self.fs.level, type_field_to_level(value))


class SingleRowClientEditTests(SignedInRepTestCase):
    """The ordinary case must not regress: one row, edited in place."""

    UID = 9402

    def setUp(self):
        self.sign_in()
        Users.objects.create(
            user_id=self.UID,
            first_name="Single",
            last_name="Row9402",
            address="2 Test St",
            zip_code="92101",
            city="San Diego",
            state="CA",
            email="test9402@example.com",
            phone_number="6195550402",
        )
        self.only = FinancialStatus.objects.create(
            user_id=self.UID,
            created_at=datetime.date(2025, 6, 1),
            new_term_with_goodloan=360,
            level=1,
            lender="ONLY LENDER",
        )

    def test_the_single_row_is_updated_in_place(self):
        response = self.client.post(
            f"/user/{self.UID}/edit/save/",
            {"first_name": "Single", "last_name": "Row9402", "zip": "92101",
             "type": "Conventional", "lender": "EDITED"},
        )
        self.assertTrue(response.json()["success"], response.json())
        self.only.refresh_from_db()
        self.assertEqual(self.only.lender, "EDITED")
        self.assertEqual(FinancialStatus.objects.filter(user_id=self.UID).count(), 1)


class NoRowsClientEditTests(SignedInRepTestCase):
    """A client with no financial_status row gets one, and it is valid."""

    UID = 9403

    def setUp(self):
        self.sign_in()
        Users.objects.create(
            user_id=self.UID,
            first_name="Bare",
            last_name="Row9403",
            address="3 Test St",
            zip_code="92101",
            city="San Diego",
            state="CA",
            email="test9403@example.com",
            phone_number="6195550403",
        )

    def test_a_row_is_created(self):
        response = self.client.post(
            f"/user/{self.UID}/edit/save/",
            {"first_name": "Bare", "last_name": "Row9403", "zip": "92101",
             "type": "Conventional", "lender": "BRAND NEW"},
        )
        self.assertTrue(response.json()["success"], response.json())
        rows = FinancialStatus.objects.filter(user_id=self.UID)
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.first().lender, "BRAND NEW")

    def test_the_new_row_carries_the_columns_the_table_requires(self):
        # created_at is NOT NULL with no database default, and the form does
        # not always post it. get_or_create would have hit an IntegrityError
        # here, not a MultipleObjectsReturned.
        self.client.post(
            f"/user/{self.UID}/edit/save/",
            {"first_name": "Bare", "last_name": "Row9403", "zip": "92101",
             "type": "Conventional"},
        )
        row = FinancialStatus.objects.get(user_id=self.UID)
        self.assertIsNotNone(row.created_at)
        self.assertEqual(row.new_term_with_goodloan, 360)


class BulkPdfRowSelectionTests(SignedInRepTestCase):
    """A4's other two sites: both bulk-PDF workers build their own row map."""

    def test_no_read_path_still_uses_first(self):
        # Source-level: the two workers assemble financial_status_dict inside
        # threaded code that a unit test cannot reach without standing up the
        # whole PDF pipeline. This is what keeps them from drifting back.
        from pathlib import Path

        from django.conf import settings

        source = Path(settings.BASE_DIR, "sales_app", "views.py").read_text()
        self.assertNotIn("financialstatus_set.first()", source)
        # Both workers build the same map the same way. Two, not one: the
        # second was added by copy-paste and is the one most likely to be
        # missed by a fix applied to the first.
        self.assertEqual(
            source.count(
                "financial_status = latest_financial_status(user)\n"
                "            if financial_status:\n"
                "                financial_status_dict[user.user_id] = financial_status"
            ),
            2,
        )
