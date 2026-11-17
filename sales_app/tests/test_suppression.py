"""DNC suppression on every outbound path (ISA-12).

One class per path the ticket names: the four exports, the two bulk PDF
jobs, the two manual-add views and Elementix promotion. Each one puts a
blacklisted person and a clean person through the path and checks the
blacklisted one never comes out the other side.

The view tests log in the way main does today -- a confirmed TOTPDevice,
force_login, and a patch of sales_app.middleware.devices_for_user. ISA-02 is
replacing that with a shared helper; switch these over when it lands.
"""

import csv
import io
import os
import shutil
import tempfile
import zipfile
from base64 import b64decode
from datetime import date
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app import suppression
from sales_app.models import DncBlacklist, ElementixProspect, FinancialStatus, Users
from sales_app.suppression import (
    CALL,
    MAIL,
    SuppressionIndex,
    is_contactable,
)


def _client(first, last, *, phone=None, email=None, zip_code="19047", **extra):
    return Users.objects.create(
        first_name=first,
        last_name=last,
        phone_number=phone,
        email=email,
        address=extra.pop("address", "1 Main St"),
        city=extra.pop("city", "Langhorne"),
        state=extra.pop("state", "PA"),
        zip_code=zip_code,
        **extra,
    )


def _blacklist(**fields):
    fields.setdefault("reason", DncBlacklist.Reason.SALES_CALL)
    fields.setdefault("added_by", "zaur")
    return DncBlacklist.objects.create(**fields)


class _Scratch:
    """A temp working directory: two of the exports write to a fixed
    filename in the CWD, and a test must not drop client files in the repo."""

    def _chdir_to_scratch(self):
        scratch = tempfile.mkdtemp()
        cwd = os.getcwd()
        os.chdir(scratch)
        self.addCleanup(os.chdir, cwd)
        self.addCleanup(shutil.rmtree, scratch, ignore_errors=True)
        return Path(scratch)


# --------------------------------------------------------------------------
# is_contactable itself
# --------------------------------------------------------------------------


class IsContactableTests(TestCase):
    databases = ["default", "for_auth"]

    def _both(self, user, channel=CALL):
        """The single lookup and the in-memory index must always agree."""
        single = is_contactable(user, channel)
        indexed = is_contactable(user, channel, index=SuppressionIndex.load())
        self.assertEqual(single[0], indexed[0])
        return single

    def test_a_clean_client_is_contactable(self):
        user = _client("Ada", "Byron", phone="+12025550101", email="ada@example.com")
        self.assertEqual(self._both(user), (True, ""))

    def test_phone_match_suppresses(self):
        row = _blacklist(phone_normalized="2025550102")
        user = _client("Phone", "Match", phone="+12025550102")
        ok, reason = self._both(user)
        self.assertFalse(ok)
        self.assertIn(str(row.id), reason)
        self.assertIn("phone", reason)

    def test_email_match_suppresses_case_insensitively(self):
        _blacklist(email="quiet@example.com")
        user = _client("Email", "Match", email="  Quiet@Example.COM ")
        ok, reason = self._both(user)
        self.assertFalse(ok)
        self.assertIn("email", reason)

    def test_name_and_zip_match_suppresses_across_a_truncated_zip(self):
        """The list holds `7762` for a Wall Township client whose ZIP is
        07762. Comparing raw would miss every leading-zero state."""
        _blacklist(first_name="Joshua", last_name="Barrington", zip_code="7762")
        user = _client("JOSHUA", "Barrington", zip_code="07762")
        ok, reason = self._both(user)
        self.assertFalse(ok)
        self.assertIn("name+ZIP", reason)

    def test_name_alone_does_not_suppress(self):
        """A SCOTT Barrington in the same ZIP is a different human being."""
        _blacklist(first_name="Joshua", last_name="Barrington", zip_code="07762")
        user = _client("Scott", "Barrington", zip_code="07762")
        self.assertTrue(self._both(user)[0])

    def test_a_removed_row_no_longer_suppresses(self):
        _blacklist(
            phone_normalized="2025550103",
            removed_at=timezone.now(),
            removed_by="zaur",
            removal_reason="wrong number",
        )
        user = _client("Removed", "Row", phone="+12025550103")
        self.assertTrue(self._both(user)[0])

    def test_the_do_not_call_flag_suppresses(self):
        """GHL's DND tag reaches us as Users.do_not_call."""
        user = _client("Ghl", "Dnd", do_not_call=True)
        ok, reason = self._both(user)
        self.assertFalse(ok)
        self.assertIn("do_not_call", reason)

    def test_every_channel_is_suppressed(self):
        """Decided 2026-10-16: call, text, email and mail all stop."""
        _blacklist(email="all@example.com")
        user = _client("All", "Channels", email="all@example.com")
        for channel in sorted(suppression.CHANNELS):
            with self.subTest(channel=channel):
                self.assertFalse(is_contactable(user, channel)[0])

    def test_an_unknown_channel_is_an_error_not_a_yes(self):
        user = _client("Typo", "Channel")
        with self.assertRaises(ValueError):
            is_contactable(user, "fax")

    def test_a_suppression_is_logged(self):
        _blacklist(phone_normalized="2025550104")
        user = _client("Logged", "Person", phone="+12025550104")
        with self.assertLogs("sales_app.suppression", level="WARNING") as captured:
            suppression.partition_contactable(
                [user], channel=MAIL, path="unit-test", actor="salvador"
            )
        line = " ".join(captured.output)
        self.assertIn(str(user.user_id), line)
        self.assertIn("unit-test", line)
        self.assertIn("salvador", line)


# --------------------------------------------------------------------------
# Exports
# --------------------------------------------------------------------------


class PrepBonzoTests(_Scratch, TestCase):
    databases = ["default", "for_auth"]

    def test_a_blacklisted_client_is_left_out_and_counted(self):
        scratch = self._chdir_to_scratch()
        clean = _client("Clean", "Bonzo", phone="+12025550201")
        dnc = _client("Dnc", "Bonzo", phone="+12025550202")
        _blacklist(phone_normalized="2025550202")

        ids_csv = scratch / "ids.csv"
        ids_csv.write_text(f"user_id\n{clean.user_id}\n{dnc.user_id}\n")
        out_csv = scratch / "bonzo.csv"
        stdout = io.StringIO()

        with mock.patch(
            "sales_app.management.commands.prep_bonzo.process_one_user",
            side_effect=lambda uid: {"user_id": uid, "x": 1},
        ), mock.patch(
            # The command closes the DB connection when it finishes, which
            # would end the test's transaction.
            "sales_app.management.commands.prep_bonzo.connection"
        ):
            call_command(
                "prep_bonzo",
                input_csv=str(ids_csv),
                output=str(out_csv),
                workers=1,
                stdout=stdout,
            )

        ids = {row["user_id"] for row in csv.DictReader(out_csv.open())}
        self.assertEqual(ids, {str(clean.user_id)})
        self.assertIn("1 suppressed", stdout.getvalue())


class ExportCallToolsBackfillTests(TestCase):
    databases = ["default", "for_auth"]

    def _run(self):
        out, err = io.StringIO(), io.StringIO()
        call_command("export_calltools_backfill", stdout=out, stderr=err)
        out.seek(0)
        return {r["phone"]: r for r in csv.DictReader(out)}, err.getvalue()

    def test_a_blacklisted_number_is_left_out_and_counted(self):
        _client("Clean", "Caller", phone="+12025550301")
        _client("Dnc", "Caller", phone="+12025550302")
        _blacklist(phone_normalized="2025550302")

        rows, summary = self._run()

        self.assertIn("+12025550301", rows)
        self.assertNotIn("+12025550302", rows)
        self.assertIn("1 suppressed", summary)

    def test_a_shared_number_goes_when_either_person_is_suppressed(self):
        """Dialling a shared line can reach the person who asked us not to."""
        _client("John", "Shared", phone="+12025550303")
        _client("Jane", "Shared", phone="+12025550303", email="jane@example.com")
        _blacklist(email="jane@example.com")

        rows, _ = self._run()

        self.assertNotIn("+12025550303", rows)


class _FinancialExportMixin(_Scratch):
    """run_mailer_clients and export_users_from_phones share their shape."""

    databases = ["default", "for_auth"]

    CONTEXT = {
        "calculated_data": {
            "calculatedData": {"totalMonthlyPayment": 1.0},
            "userData": {},
        }
    }

    def _patch_financials(self, module):
        patcher = mock.patch(
            f"sales_app.management.commands.{module}.get_user_financial_data",
            return_value=self.CONTEXT,
        )
        patcher.start()
        self.addCleanup(patcher.stop)


class RunMailerClientsTests(_FinancialExportMixin, TestCase):
    def test_a_blacklisted_client_is_left_out_and_counted(self):
        scratch = self._chdir_to_scratch()
        self._patch_financials("run_mailer_clients")
        # The mailer's input gate (CALC-09) has its own tests; this hand-built
        # context carries none of those inputs.
        gate = mock.patch(
            "sales_app.management.commands.run_mailer_clients.blockers_for_mailer",
            return_value=[],
        )
        gate.start()
        self.addCleanup(gate.stop)
        clean = _client("Clean", "Mailer")
        dnc = _client("Dnc", "Mailer", email="dnc.mailer@example.com")
        _blacklist(email="dnc.mailer@example.com")

        ids_csv = scratch / "ids.csv"
        ids_csv.write_text(f"user_id\n{clean.user_id}\n{dnc.user_id}\n")
        stdout = io.StringIO()
        call_command("run_mailer_clients", user_ids_csv=str(ids_csv), stdout=stdout)

        names = {
            row["Last Name"] + "/" + row["First Name"]
            for row in csv.DictReader((scratch / "user_financials2.csv").open())
        }
        self.assertEqual(names, {"Mailer/Clean"})
        self.assertIn("1 suppressed", stdout.getvalue())


class ExportUsersFromPhonesTests(_FinancialExportMixin, TestCase):
    def test_a_blacklisted_client_is_left_out_and_counted(self):
        scratch = self._chdir_to_scratch()
        self._patch_financials("export_users_from_phones")
        _client("Clean", "Phones", phone="+12025550401")
        _client("Dnc", "Phones", phone="+12025550402")
        _blacklist(phone_normalized="2025550402")

        phones_csv = scratch / "phones.csv"
        phones_csv.write_text("phone_number\n+12025550401\n+12025550402\n")
        stdout = io.StringIO()
        call_command(
            "export_users_from_phones", phones_csv=str(phones_csv), stdout=stdout
        )

        phones = {
            row["Phone Number"]
            for row in csv.DictReader((scratch / "user_financials_by_phone.csv").open())
        }
        self.assertEqual(phones, {"+12025550401"})
        self.assertIn("1 suppressed", stdout.getvalue())


# --------------------------------------------------------------------------
# Bulk PDF jobs
# --------------------------------------------------------------------------


class _BulkPdfMixin:
    databases = ["default", "for_auth"]

    def setUp(self):
        self.clean = _client("Clean", "Bulk")
        self.dnc = _client("Dnc", "Bulk", phone="+12025550501")
        _blacklist(phone_normalized="2025550501")

        self.generated_for = []

        def fake_pdf(user, *args, **kwargs):
            self.generated_for.append(user.user_id)
            return (f"{user.user_id}.pdf", b"%PDF-1.4 fake")

        for target, kwargs in (
            (
                "sales_app.views.generate_pdf_for_user_web_optimized",
                {"side_effect": fake_pdf},
            ),
            # The job reports through the cache; capture it in memory.
            ("sales_app.views.cache", {}),
        ):
            patcher = mock.patch(target, **kwargs)
            started = patcher.start()
            self.addCleanup(patcher.stop)
            if target.endswith("cache"):
                self.cache = started

    def _final_result(self):
        return self.cache.set.call_args_list[-1].args[1]


class BulkPdfZipTests(_BulkPdfMixin, TestCase):
    def test_a_blacklisted_client_gets_no_pdf_and_is_listed(self):
        from sales_app.views import _process_bulk_pdf_generation_zip_background

        _process_bulk_pdf_generation_zip_background(
            "job",
            [self.clean.user_id, self.dnc.user_id],
            "book",
            "batch",
            "https",
            "testserver",
            1,
        )
        result = self._final_result()

        self.assertEqual(result["status"], "completed")
        self.assertEqual(self.generated_for, [self.clean.user_id])
        self.assertEqual(result["suppressed_count"], 1)
        self.assertEqual(result["suppressed"][0]["user_id"], self.dnc.user_id)
        self.assertEqual(result["total_processed"], 2)

        archive = zipfile.ZipFile(io.BytesIO(b64decode(result["zip_data"])))
        names = archive.namelist()
        self.assertNotIn(f"{self.dnc.user_id}.pdf", names)
        mail_list = archive.read("clients_list.csv").decode()
        self.assertNotIn("Dnc", mail_list)
        listed = archive.read("suppressed_dnc.csv").decode()
        self.assertIn(str(self.dnc.user_id), listed)
        # The skip list must never double as a mail file.
        self.assertNotIn("1 Main St", listed)


class BulkPdfS3Tests(_BulkPdfMixin, TestCase):
    def test_a_blacklisted_client_gets_no_pdf_and_is_listed(self):
        from sales_app.views import _process_bulk_pdf_generation_s3_background

        uploads = {}
        s3 = mock.MagicMock()
        s3.upload_pdf_to_s3.return_value = True
        s3.upload_csv_to_s3.side_effect = (
            lambda body, key: uploads.__setitem__(key, body) or True
        )
        s3.generate_presigned_url.side_effect = lambda key: f"https://s3/{key}"

        with mock.patch("sales_app.utils.s3_utils.s3_manager", s3), mock.patch(
            "sales_app.views.outline_pdf_bytes", side_effect=lambda b: b
        ):
            _process_bulk_pdf_generation_s3_background(
                "job",
                [self.clean.user_id, self.dnc.user_id],
                "book",
                "batch",
                "https",
                "testserver",
                1,
            )
        result = self._final_result()

        self.assertEqual(result["status"], "completed")
        self.assertEqual(self.generated_for, [self.clean.user_id])
        self.assertEqual(result["suppressed_count"], 1)
        self.assertIn("suppressed_dnc.csv", result["suppressed_csv_url"])
        (listed,) = [v for k, v in uploads.items() if k.endswith("suppressed_dnc.csv")]
        self.assertIn(str(self.dnc.user_id), listed)


# --------------------------------------------------------------------------
# Manual add and Elementix promotion
# --------------------------------------------------------------------------


class _LoggedInMixin:
    databases = ["default", "for_auth"]
    EXTRA_PERMS = ()

    def setUp(self):
        self.rep = self._make_user("rep", ())
        self.manager = self._make_user("dncmanager", ("can_manage_dnc",))
        self.client = Client()

    def _make_user(self, username, perms):
        user = get_user_model().objects.create_user(
            username=username, password="Str0ngPass!234"
        )
        for codename in (*self.EXTRA_PERMS, *perms):
            user.user_permissions.add(Permission.objects.get(codename=codename))
        # Permission lookups are cached per instance; re-fetch.
        return get_user_model().objects.get(pk=user.pk)

    def _login(self, user):
        with mock.patch("auth_app.signals.DEBUG", True):
            device = TOTPDevice.objects.create(
                user=user, name="default", confirmed=True
            )
            self.client.force_login(user)
        patcher = mock.patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        patcher.start()
        self.addCleanup(patcher.stop)


@override_settings(SECURE_SSL_REDIRECT=False)
class SaveNewClientTests(_LoggedInMixin, TestCase):
    def _post(self, user, **extra):
        self._login(user)
        payload = {
            "first_name": "Quiet",
            "last_name": "Person",
            "phone": "(202) 555-0601",
            "zip": "19047",
            "created_date": "01/15/2026",
            "new_term_with_goodloan": "360",
        }
        payload.update(extra)
        return self.client.post(reverse("save_new_client"), payload).json()

    def test_a_rep_cannot_add_a_blacklisted_person(self):
        _blacklist(phone_normalized="2025550601")
        body = self._post(self.rep)
        self.assertFalse(body["success"])
        self.assertIn("DNC list", body["message"])
        self.assertFalse(Users.objects.filter(last_name="Person").exists())

    def test_a_dnc_manager_may_add_them_and_they_are_marked(self):
        _blacklist(phone_normalized="2025550601")
        body = self._post(self.manager)
        self.assertTrue(body["success"], body)
        self.assertTrue(Users.objects.get(last_name="Person").do_not_call)

    def test_a_clean_person_is_added_as_before(self):
        body = self._post(self.rep)
        self.assertTrue(body["success"], body)
        self.assertFalse(Users.objects.get(last_name="Person").do_not_call)


class _FakeStatusFormSet:
    def __init__(self, *args, **kwargs):
        self.instance = None

    def is_valid(self):
        return True

    def save(self, commit=False):
        return [FinancialStatus(created_at=date.today())]


class _FakeMetricsFormSet(_FakeStatusFormSet):
    def save(self, commit=False):
        return []


@override_settings(SECURE_SSL_REDIRECT=False)
class AddNewClientTests(_LoggedInMixin, TestCase):
    """The formset view. The formsets are stubbed (as in test_database) --
    what is under test is the gate before the save, not formset parsing."""

    def _post(self, user):
        self._login(user)
        with mock.patch(
            "sales_app.views.inlineformset_factory",
            side_effect=[_FakeStatusFormSet, _FakeMetricsFormSet],
        ):
            return self.client.post(
                reverse("add_new_client"),
                {
                    "first_name": "Formset",
                    "last_name": "Person",
                    "email": "formset@example.com",
                },
            )

    def test_a_rep_cannot_add_a_blacklisted_person(self):
        _blacklist(email="formset@example.com")
        response = self._post(self.rep)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Users.objects.filter(last_name="Person").exists())
        self.assertContains(response, "DNC list")

    def test_a_dnc_manager_may_add_them_and_they_are_marked(self):
        _blacklist(email="formset@example.com")
        response = self._post(self.manager)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Users.objects.get(last_name="Person").do_not_call)


@override_settings(SECURE_SSL_REDIRECT=False)
class ElementixPromotionTests(_LoggedInMixin, TestCase):
    EXTRA_PERMS = ("can_access_investor_search",)

    def setUp(self):
        super().setUp()
        self.prospect = ElementixProspect.objects.create(
            elementix_person_id="elx-quiet",
            name="GEORGE KARTOZIA",
            state="MD",
            created_by="rep",
        )

    def _promote(self, user):
        self._login(user)
        return self.client.post(
            reverse("elementix_promote_prospect", args=(self.prospect.pk,))
        )

    def test_a_rep_cannot_promote_a_blacklisted_person(self):
        _blacklist(
            first_name="George", last_name="Kartozia", state="MD", zip_code="20910"
        )
        response = self._promote(self.rep)
        self.assertEqual(response.status_code, 302)
        self.prospect.refresh_from_db()
        self.assertIsNone(self.prospect.promoted_user_id)
        self.assertFalse(Users.objects.filter(last_name="KARTOZIA").exists())

    def test_the_same_name_in_another_state_is_not_blocked(self):
        _blacklist(
            first_name="George", last_name="Kartozia", state="VA", zip_code="22201"
        )
        self._promote(self.rep)
        self.prospect.refresh_from_db()
        self.assertIsNotNone(self.prospect.promoted_user_id)

    def test_a_dnc_manager_may_promote_and_the_client_is_marked(self):
        _blacklist(
            first_name="George", last_name="Kartozia", state="MD", zip_code="20910"
        )
        self._promote(self.manager)
        self.prospect.refresh_from_db()
        client = Users.objects.get(user_id=self.prospect.promoted_user_id)
        self.assertTrue(client.do_not_call)
