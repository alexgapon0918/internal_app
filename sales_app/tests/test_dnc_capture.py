"""Deleting a client can put them on the DNC list (EXSTNGIMPL-265).

The ticket's whole premise: "When a client asks to be put on Do Not Call, we
delete them from the database. But the next time we purchase a lead data batch,
the same person can come back in." delete_client is where that deletion happens,
so it is where the surviving record has to be written.

The test-client scaffolding here (2FA device, SECURE_SSL_REDIRECT override,
patched auth_app.signals.DEBUG, databases = default + for_auth) is not
incidental -- delete_client is gated by @login_required and
@permission_required, and the two-factor middleware gates every request. The
recipe is lifted wholesale from test_delete_client_cleanup.py, which documents
why each piece is needed. Going through the real view rather than calling a
helper is the point: the DNC copy has to survive the decorators, the middleware
and the POST parsing, not just the function body.
"""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import DncBlacklist, FinancialStatus, Users

AuthUser = get_user_model()


@override_settings(SECURE_SSL_REDIRECT=False)
class DeleteClientDncCaptureTests(TestCase):
    databases = ["default", "for_auth"]

    @classmethod
    def setUpTestData(cls):
        cls.rep = AuthUser.objects.create_user(
            username="dnccapturerep",
            password="TestPass123!@#",
            email="dnccapturerep@example.com",
        )
        cls.rep.user_permissions.add(
            Permission.objects.get(codename="can_delete_client")
        )

    def setUp(self):
        self.client = Client()
        self.user_id = 502001
        Users.objects.create(
            user_id=self.user_id,
            first_name="John",
            last_name="Rodier",
            address="1 TEST LN",
            zip_code="07762",
            city="WALL TOWNSHIP",
            state="NJ",
            email="John.Rodier@Example.com",
            phone_number="+17328014045",
        )
        FinancialStatus.objects.create(
            user_id=self.user_id,
            created_at=date.today(),
            new_term_with_goodloan=180,
            level=1,
            home_market_value=Decimal("300000.00"),
            purchase_price=Decimal("300000.00"),
        )

    def _delete_as_rep(self, data=None):
        with patch("auth_app.signals.DEBUG", True):
            device = TOTPDevice.objects.create(
                user=self.rep, name="default", confirmed=True
            )
            self.client.force_login(self.rep)
        with patch("sales_app.middleware.devices_for_user", return_value=[device]):
            return self.client.post(
                reverse("delete_client", args=[self.user_id]), data or {}
            )

    def test_plain_delete_does_not_blacklist(self):
        """Reps delete test records and duplicates. Only a DNC request blacklists."""
        response = self._delete_as_rep()
        self.assertNotEqual(response.status_code, 403)
        self.assertFalse(Users.objects.filter(user_id=self.user_id).exists())
        self.assertEqual(DncBlacklist.objects.count(), 0)

    def test_delete_with_the_dnc_box_ticked_blacklists_first(self):
        response = self._delete_as_rep({"dnc": "1", "dnc_notes": "asked on the call"})
        self.assertNotEqual(response.status_code, 403)
        self.assertFalse(Users.objects.filter(user_id=self.user_id).exists())

        row = DncBlacklist.objects.get()
        self.assertEqual(row.phone_normalized, "7328014045")
        self.assertEqual(row.email, "john.rodier@example.com")
        self.assertEqual(row.name_zip_key, "JOHN|RODIER|07762")
        self.assertEqual(row.source_user_id, self.user_id)
        self.assertEqual(row.added_by, "dnccapturerep")
        self.assertEqual(row.reason, DncBlacklist.Reason.PORTAL_REQUEST)
        self.assertEqual(row.notes, "asked on the call")

    def test_the_record_survives_the_client(self):
        """The whole point of the ticket, asserted directly."""
        self._delete_as_rep({"dnc": "1"})
        self.assertFalse(Users.objects.filter(user_id=self.user_id).exists())
        self.assertTrue(DncBlacklist.objects.active().exists())

    def test_a_failed_copy_does_not_delete_the_client(self):
        """If we cannot record the request, we must not destroy the evidence.

        The blacklist row is the ONLY thing that will remember this person after
        the delete. Deleting anyway on a failed copy would lose both the client
        and the request in one action.
        """
        with patch(
            "sales_app.dnc.add_to_blacklist", side_effect=RuntimeError("db down")
        ):
            response = self._delete_as_rep({"dnc": "1"})

        self.assertNotEqual(response.status_code, 403)
        self.assertTrue(Users.objects.filter(user_id=self.user_id).exists())
        self.assertEqual(DncBlacklist.objects.count(), 0)


class DeleteModalMarkupTests(TestCase):
    """The checkbox has to be INSIDE the delete form.

    A checkbox rendered outside its form submits nothing. The failure mode is
    silent and exactly wrong: the rep ticks the box, the client is deleted, no
    DNC row is written, and the next batch re-imports the person -- the precise
    bug this ticket exists to fix, reintroduced by a markup mistake no view test
    would ever catch.
    """

    databases = ["default"]

    def _render(self):
        from django.template.loader import render_to_string

        user = Users(user_id=503001, first_name="Test", last_name="Client")
        return render_to_string(
            "user_action_buttons.html",
            {"user": user, "perms": {"auth_app": {"can_delete_client": True}}},
        )

    def test_the_dnc_checkbox_renders(self):
        html = self._render()
        self.assertIn('name="dnc"', html)
        self.assertIn('name="dnc_notes"', html)

    def test_the_checkbox_is_inside_the_delete_form(self):
        html = self._render()
        form_start = html.index('action="/user/503001/delete/"')
        form_end = html.index("</form>", form_start)
        form_html = html[form_start:form_end]
        self.assertIn('name="dnc"', form_html)
        self.assertIn('name="dnc_notes"', form_html)
        self.assertIn('type="submit"', form_html)


class SeedDncBlacklistCommandTests(TestCase):
    """Bulk-seeding the list from a CSV of historical requests."""

    databases = ["default"]

    def _csv(self, rows):
        import csv
        import tempfile
        from pathlib import Path

        path = Path(tempfile.mkdtemp()) / "seed.csv"
        with path.open("w", newline="") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=[
                    "first_name", "last_name", "phone", "email", "zip_code", "notes",
                ],
            )
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
        return str(path)

    def _run(self, path, *args):
        from io import StringIO

        from django.core.management import call_command

        out = StringIO()
        call_command("seed_dnc_blacklist", path, *args, stdout=out)
        return out.getvalue()

    ROW_RODIER = {
        "first_name": "John", "last_name": "Rodier", "phone": "(732) 801-4045",
        "email": "", "zip_code": "07762", "notes": "jane 2026-08-14",
    }

    def test_dry_run_writes_nothing(self):
        """Every destructive path in this codebase makes the caller ask."""
        output = self._run(self._csv([self.ROW_RODIER]))
        self.assertEqual(DncBlacklist.objects.count(), 0)
        self.assertIn("DRY-RUN", output)
        self.assertIn("would add 1", output)

    def test_execute_writes_the_rows(self):
        path = self._csv([
            self.ROW_RODIER,
            {"first_name": "Joshua", "last_name": "Barrington", "phone": "",
             "email": "joshua@example.com", "zip_code": "07762", "notes": ""},
        ])
        self._run(path, "--execute")
        self.assertEqual(DncBlacklist.objects.active().count(), 2)
        rodier = DncBlacklist.objects.get(last_name="Rodier")
        self.assertEqual(rodier.phone_normalized, "7328014045")
        self.assertEqual(rodier.phone_raw, "(732) 801-4045")
        self.assertEqual(rodier.reason, DncBlacklist.Reason.BULK_IMPORT)
        self.assertEqual(rodier.notes, "jane 2026-08-14")

    def test_a_row_with_no_usable_key_is_reported_not_written(self):
        path = self._csv([
            {"first_name": "", "last_name": "", "phone": "", "email": "",
             "zip_code": "", "notes": "nothing here"},
        ])
        output = self._run(path, "--execute")
        self.assertEqual(DncBlacklist.objects.count(), 0)
        self.assertIn("skipped 1", output)

    def test_a_name_with_no_zip_is_skipped_not_guessed(self):
        """jane's seed list is exactly this shape, and it must not half-work.

        A bare first+last is not a usable key: production holds a SCOTT
        Barrington who is a different person from the JOSHUA Barrington jane
        asked us to suppress. Refusing is the only safe answer.
        """
        path = self._csv([
            {"first_name": "Joshua", "last_name": "Barrington", "phone": "",
             "email": "", "zip_code": "", "notes": "jane 2026-08-14"},
        ])
        output = self._run(path, "--execute")
        self.assertEqual(DncBlacklist.objects.count(), 0)
        self.assertIn("skipped 1", output)

    def test_rerunning_the_same_file_adds_nothing(self):
        path = self._csv([self.ROW_RODIER])
        self._run(path, "--execute")
        self._run(path, "--execute")
        self.assertEqual(DncBlacklist.objects.count(), 1)

    def test_a_missing_required_column_fails_loudly(self):
        import csv
        import tempfile
        from pathlib import Path

        from django.core.management.base import CommandError

        path = Path(tempfile.mkdtemp()) / "bad.csv"
        with path.open("w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["first_name", "last_name"])
            writer.writerow(["John", "Rodier"])

        with self.assertRaises(CommandError):
            self._run(str(path), "--execute")
