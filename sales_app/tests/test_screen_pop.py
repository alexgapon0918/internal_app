"""Resolver tests for the CallTools screen pop.

Needs a database: it creates rows in the unmanaged `users` table. Confirm
DB_HOST_FOR_TEST/DB_PORT_FOR_TEST point at the LOCAL test DB (port 5433) --
this repo's checked-in .env points DB_HOST at the production RDS.
"""

import codecs
import csv
import io
import shutil
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import Users
from sales_app.screen_pop import resolve_screen_pop

User = get_user_model()


def _make(first, last, phone, primary_user_id=None):
    """Create a Users row, optionally marked as a merged duplicate.

    `primary_user_id` is a real column on the `users` table but is
    deliberately NOT on the model -- adding it would break the positional
    data[] contract -- so it is set with raw SQL.
    """
    u = Users.objects.create(first_name=first, last_name=last, phone_number=phone)
    if primary_user_id is not None:
        with connection.cursor() as cur:
            cur.execute(
                "UPDATE users SET primary_user_id = %s WHERE user_id = %s",
                [primary_user_id, u.user_id],
            )
    return u


class TestUsersSchemaReconciled(TestCase):
    """Guard the schema this module depends on but the Users model does not declare.

    `primary_user_id` exists on production and in no migration until
    0030_users_primary_user_id. Every long-lived database already had it,
    hand-patched, so the gap only appeared on a fresh one -- where it took out
    all 15 tests below with an opaque `column "primary_user_id" does not
    exist`. These two assertions fail first, and say what is actually wrong.
    """

    databases = ["default"]

    def test_primary_user_id_column_exists(self):
        with connection.cursor() as cur:
            cur.execute(
                "SELECT data_type, is_nullable FROM information_schema.columns "
                "WHERE table_name = 'users' AND column_name = 'primary_user_id'"
            )
            row = cur.fetchone()

        self.assertIsNotNone(
            row,
            "users.primary_user_id is missing -- 0030_users_primary_user_id "
            "should have added it. screen_pop filters on this column to avoid "
            "popping the stale half of a merged duplicate pair.",
        )
        self.assertEqual(row[0], "integer")
        self.assertEqual(row[1], "YES", "the column must stay nullable")

    def test_primary_user_id_foreign_key_matches_production(self):
        with connection.cursor() as cur:
            cur.execute(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid = 'users'::regclass "
                "AND conname = 'users_primary_user_id_fkey'"
            )
            row = cur.fetchone()

        self.assertIsNotNone(row, "users_primary_user_id_fkey is missing")
        self.assertIn("ON DELETE SET NULL", row[0])


class TestResolveScreenPop(TestCase):
    databases = ["default", "for_auth"]

    def test_user_id_wins_over_phone(self):
        target = _make("Ada", "Byron", "+12025550111")
        _make("Someone", "Else", "+12025550999")

        result = resolve_screen_pop(user_id=target.user_id, phone="+12025550999")

        self.assertEqual(result.kind, "match")
        self.assertEqual(result.user_id, target.user_id)

    def test_blank_user_id_falls_back_to_phone(self):
        target = _make("Grace", "Hopper", "+12025550222")

        result = resolve_screen_pop(user_id="", phone="+12025550222")

        self.assertEqual(result.kind, "match")
        self.assertEqual(result.user_id, target.user_id)

    def test_unresolvable_user_id_falls_back_to_phone(self):
        """A stale or mistyped id must not dead-end the agent mid-call."""
        target = _make("Alan", "Turing", "+12025550333")

        result = resolve_screen_pop(user_id=99999999, phone="+12025550333")

        self.assertEqual(result.kind, "match")
        self.assertEqual(result.user_id, target.user_id)

    def test_oversized_user_id_falls_back_to_phone(self):
        """goodloan_user_id comes from vendor/CSV data (Task 4's backfill), so
        an oversized value is plausible and must degrade to the phone fallback.

        Note this passes with or without the explicit range check in
        screen_pop -- the ORM already discards an out-of-range `pk=` without
        querying. It guards the behaviour, not the range check.
        """
        target = _make("Rosa", "Parks", "+12025551111")

        result = resolve_screen_pop(user_id=99999999999999, phone="+12025551111")

        self.assertEqual(result.kind, "match")
        self.assertEqual(result.user_id, target.user_id)

    def test_phone_is_normalised_before_lookup(self):
        target = _make("Katherine", "Johnson", "+12025550444")

        result = resolve_screen_pop(user_id=None, phone="(202) 555-0444")

        self.assertEqual(result.kind, "match")
        self.assertEqual(result.user_id, target.user_id)

    def test_two_people_on_one_number_is_ambiguous(self):
        a = _make("John", "Smith", "+12025550555")
        b = _make("Jane", "Smith", "+12025550555")

        result = resolve_screen_pop(user_id=None, phone="+12025550555")

        self.assertEqual(result.kind, "ambiguous")
        self.assertEqual(
            sorted(c.user_id for c in result.candidates), sorted([a.user_id, b.user_id])
        )

    def test_merged_duplicates_are_excluded(self):
        """The stale half of a merged pair often shows HIGHER savings, so it
        must never be what the agent sees."""
        live = _make("Joanna", "Felt", "+12025550666")
        _make("Joanna", "Felt", "+12025550666", primary_user_id=live.user_id)

        result = resolve_screen_pop(user_id=None, phone="+12025550666")

        self.assertEqual(result.kind, "match")
        self.assertEqual(result.user_id, live.user_id)

    def test_three_people_share_one_number_is_ambiguous(self):
        a = _make("Ann", "Lee", "+12025550888")
        b = _make("Ben", "Lee", "+12025550888")
        c = _make("Cara", "Lee", "+12025550888")

        result = resolve_screen_pop(user_id=None, phone="+12025550888")

        self.assertEqual(result.kind, "ambiguous")
        self.assertEqual(
            sorted(cand.user_id for cand in result.candidates),
            sorted([a.user_id, b.user_id, c.user_id]),
        )

    def test_user_id_pointing_at_merged_duplicate_falls_back_to_phone(self):
        """goodloan_user_id is written once at backfill time and can go
        stale after a later merge; it must not show the stale half just
        because the id still resolves to a row."""
        live = _make("Nora", "Diaz", "+12025550999")
        stale = _make("Nora", "Diaz", "+12025550999", primary_user_id=live.user_id)

        result = resolve_screen_pop(user_id=stale.user_id, phone="+12025550999")

        self.assertEqual(result.kind, "match")
        self.assertEqual(result.user_id, live.user_id)

    def test_user_id_pointing_at_merged_duplicate_without_phone_is_unknown(self):
        live = _make("Otto", "Reyes", "+12025551000")
        stale = _make("Otto", "Reyes", "+12025551000", primary_user_id=live.user_id)

        result = resolve_screen_pop(user_id=stale.user_id, phone=None)

        self.assertEqual(result.kind, "unknown")

    def test_unknown_number(self):
        result = resolve_screen_pop(user_id=None, phone="+12025550777")

        self.assertEqual(result.kind, "unknown")
        self.assertEqual(result.phone, "+12025550777")

    def test_no_identifiers_at_all(self):
        result = resolve_screen_pop(user_id=None, phone=None)

        self.assertEqual(result.kind, "unknown")
        self.assertIsNone(result.phone)

    def test_unparseable_phone_is_unknown_not_a_crash(self):
        result = resolve_screen_pop(user_id=None, phone="anonymous")

        self.assertEqual(result.kind, "unknown")

    def test_phone_shaped_garbage_is_rejected_not_echoed_back(self):
        """format_phone_for_storage returns its input UNCHANGED when it can't
        extract 10 digits, so "+1abcde12345" -- 12 chars, starts "+1" -- gets
        past a startswith/length guard and reaches the query unnormalised.
        It must be rejected on shape, and must not come back on the result,
        where the caller would render it or prefill it into a new client.
        """
        result = resolve_screen_pop(user_id=None, phone="+1abcde12345")

        self.assertEqual(result.kind, "unknown")
        self.assertIsNone(result.phone)


@override_settings(SECURE_SSL_REDIRECT=False)
class TestScreenPopView(TestCase):
    """SECURE_SSL_REDIRECT is True in settings, so without the override
    SecurityMiddleware 301s every test-client request before the view runs."""

    databases = ["default", "for_auth"]

    def setUp(self):
        # auth_app.signals.log_user_login writes a NOT-NULL ip_address on every
        # login, and force_login builds a request with no REMOTE_ADDR.
        self.debug_patch = patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        self.staff = User.objects.create_user(
            username="agent", password="TestPass123!@#", email="agent@example.com"
        )
        self.client.force_login(self.staff)
        # Enforce2FAMiddleware redirects any authenticated user with no
        # confirmed OTP device to two_factor:setup.
        self.otp_device = TOTPDevice.objects.create(
            user=self.staff, name="default", confirmed=True
        )
        self.otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[self.otp_device]
        )
        self.otp_patch.start()
        self.addCleanup(self.otp_patch.stop)

        self.url = reverse("screen_pop")

    def test_requires_login(self):
        self.client.logout()

        resp = self.client.get(self.url, {"user_id": 1})

        self.assertIn(resp.status_code, (302, 403))
        if resp.status_code == 302:
            # Redirected to login, not bounced back to the pop itself.
            self.assertNotIn("/screen-pop/?", resp["Location"])

    def test_match_redirects_to_the_deal_page(self):
        target = _make("Ada", "Byron", "+12025551011")

        resp = self.client.get(self.url, {"user_id": target.user_id, "phone": ""})

        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            resp["Location"], reverse("user_detail", args=[target.user_id])
        )

    def test_phone_fallback_redirects(self):
        target = _make("Grace", "Hopper", "+12025551022")

        resp = self.client.get(self.url, {"user_id": "", "phone": "+12025551022"})

        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            resp["Location"], reverse("user_detail", args=[target.user_id])
        )

    def test_ambiguous_renders_a_chooser_listing_both(self):
        a = _make("John", "Smith", "+12025551033")
        b = _make("Jane", "Smith", "+12025551033")

        resp = self.client.get(self.url, {"phone": "+12025551033"})

        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "screen_pop_choose.html")
        body = resp.content.decode()
        self.assertIn(reverse("user_detail", args=[a.user_id]), body)
        self.assertIn(reverse("user_detail", args=[b.user_id]), body)

    def test_only_get_is_allowed(self):
        """A Connector fires a GET from the agent's browser; nothing should be
        able to reach this lookup by POST/PUT/DELETE. The route is live and
        session-authenticated, so an agent already logged in is exactly who a
        cross-site POST would ride."""
        for method in ("post", "put", "delete"):
            with self.subTest(method=method):
                resp = getattr(self.client, method)(self.url, {"phone": "+12025551055"})

                self.assertEqual(resp.status_code, 405)

    def test_unknown_number_renders_the_chooser_with_no_candidates(self):
        resp = self.client.get(self.url, {"phone": "+12025551044"})

        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "screen_pop_choose.html")
        self.assertEqual(list(resp.context["candidates"]), [])
        self.assertIn("+1 (202) 555-1044", resp.content.decode())


class TestExportCallToolsBackfill(TestCase):
    """The CSV that carries goodloan_user_id into CallTools contacts.

    One row per distinct phone number, matched on phone at upload time.
    """

    databases = ["default", "for_auth"]

    def _run(self):
        out = io.StringIO()
        call_command("export_calltools_backfill", stdout=out)
        out.seek(0)
        return list(csv.DictReader(out))

    def test_unique_number_gets_its_user_id(self):
        target = _make("Ada", "Byron", "+12025552011")

        rows = {r["phone"]: r for r in self._run()}

        self.assertEqual(rows["+12025552011"]["goodloan_user_id"], str(target.user_id))
        self.assertEqual(rows["+12025552011"]["first_name"], "Ada")

    def test_shared_number_is_emitted_blank(self):
        """Two live clients on one line: leave it unmapped so the pop asks
        the agent rather than guessing."""
        _make("John", "Smith", "+12025552022")
        _make("Jane", "Smith", "+12025552022")

        rows = [r for r in self._run() if r["phone"] == "+12025552022"]

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["goodloan_user_id"], "")

    def test_merged_duplicate_does_not_make_a_number_ambiguous(self):
        live = _make("Joanna", "Felt", "+12025552033")
        _make("Joanna", "Felt", "+12025552033", primary_user_id=live.user_id)

        rows = {r["phone"]: r for r in self._run()}

        self.assertEqual(rows["+12025552033"]["goodloan_user_id"], str(live.user_id))

    def test_rows_without_a_usable_phone_are_skipped(self):
        _make("No", "Phone", "")
        _make("Bad", "Phone", "12")

        phones = [r["phone"] for r in self._run()]

        self.assertNotIn("", phones)
        self.assertNotIn("12", phones)

    def test_out_writes_utf8_with_no_bom_and_unix_endings(self):
        """--out exists so the file never goes through shell redirection.

        PowerShell 5.1 writes UTF-8 *with a BOM*, which makes the first header
        "﻿phone" and stops CallTools matching that column; it also writes
        CRLF, which the csv module has already terminated.
        """
        _make("Zoe", "Marchand", "+12025552044")
        path = Path(tempfile.mkdtemp()) / "backfill.csv"
        self.addCleanup(shutil.rmtree, path.parent, ignore_errors=True)

        call_command("export_calltools_backfill", out=str(path))

        raw = path.read_bytes()
        self.assertFalse(raw.startswith(codecs.BOM_UTF8), "BOM in the CSV")
        self.assertNotIn(b"\r\n", raw)
        self.assertTrue(raw.decode("utf-8").startswith("phone,first_name,"))

    def test_out_keeps_non_ascii_names_intact(self):
        """Names carry accents; a cp1252 round-trip would mangle them."""
        _make("Zoé", "Nuñez", "+12025552055")
        path = Path(tempfile.mkdtemp()) / "backfill.csv"
        self.addCleanup(shutil.rmtree, path.parent, ignore_errors=True)

        call_command("export_calltools_backfill", out=str(path))

        self.assertIn("Zoé", path.read_text(encoding="utf-8"))
