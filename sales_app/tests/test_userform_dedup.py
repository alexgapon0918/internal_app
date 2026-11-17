"""
EXSTNGIMPL-143 / EXSTNGIMPL-323: Regression tests for UserForm.clean()
pre-INSERT dedup (email, phone, and name+address+ZIP aliases).

Background
----------
PR #183 (EXSTNGIMPL-216) wrapped ``add_new_client_view`` in
``transaction.atomic`` so a partial save no longer leaves orphan ``users``
rows. That fixed atomicity but did NOT add an explicit cross-row uniqueness
check on email or phone_number — those columns have no UNIQUE constraint,
and the existing partial index ``idx_users_dedup_name_addr_zip`` only fires
when both ``address`` and ``zip_code`` are populated AND match. Two browser
tabs racing through Add Client with a missing address (or a typo in one
tab's address) still produce a duplicate row.

EXSTNGIMPL-323: that same index compares raw ``zip_code`` text, so a legacy
truncated ``1720`` does not collide with a newly ingested ``01720`` until
``backfill_truncated_zip_codes --apply``. Application-layer dedup uses
``zip_dedup_keys`` so those strings match here even before backfill.

This module exercises the pre-INSERT dedup check added to
``UserForm.clean`` so duplicates are caught at form validation time with a
field-level ``ValidationError`` rather than after the atomic block opens.

The legacy stack's full test suite requires a live Postgres test database
because the ``Users`` model is ``managed = False`` and the test runner does
not auto-create schema. To keep these tests runnable in CI environments
that lack a Postgres fixture, the queryset interaction with
``Users.objects`` is patched with ``unittest.mock.patch``. The form code
itself is exercised end-to-end (full ``is_valid()`` cycle, including the
existing ``clean_phone_number`` and ``clean_birth_date`` paths) — only the
DB lookup is mocked.
"""

from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from sales_app.models import Users
from sales_app.views import (
    UserForm,
    _check_email_phone_duplicates,
    _check_name_address_zip_duplicates,
)


def _build_post(**overrides):
    """Build a minimal valid POST dict for UserForm.

    Defaults to a clean record with no email/phone collisions. Test cases
    override individual fields to exercise specific branches.
    """
    base = {
        "first_name": "Alice",
        "last_name": "Tester",
        "middle_name": "",
        "email": "alice.tester@example.com",
        "phone_number": "+1 (212) 555-0123",
        "birth_date": "01/1990",
        "address": "1 Test Way",
        "state": "NY",
        "zip_code": "10001",
        "city": "New York",
        "fico": 700,
        "cognito_sub": "",
        "cognito_username": "",
    }
    base.update(overrides)
    return base


def _qs(found):
    """Return a stub Users.objects queryset whose ``.filter(...).exclude(...)`` chain
    terminates in ``.exists() -> found``."""
    qs = MagicMock(name="qs")
    qs.exists.return_value = found
    qs.exclude.return_value = qs  # exclude(pk=...) returns same chainable qs
    return qs


class UserFormDedupTests(SimpleTestCase):
    """UserForm.clean rejects email/phone/name+addr+ZIP duplicates."""

    @patch("sales_app.views.Users.objects")
    def test_unique_email_and_phone_passes(self, objects):
        """Happy path: no existing rows match — form validates."""
        objects.filter.return_value = _qs(found=False)

        form = UserForm(_build_post())

        self.assertTrue(form.is_valid(), form.errors)
        # email, phone, and name+address+ZIP lookups
        self.assertGreaterEqual(objects.filter.call_count, 3)

    @patch("sales_app.views.Users.objects")
    def test_duplicate_email_rejected(self, objects):
        """An existing row with the same email (case-insensitive) blocks save."""
        email_qs = _qs(found=True)
        phone_qs = _qs(found=False)
        zip_qs = _qs(found=False)
        objects.filter.side_effect = [email_qs, phone_qs, zip_qs]

        form = UserForm(_build_post(email="ALICE.TESTER@example.com"))

        self.assertFalse(form.is_valid())
        self.assertIn("email", form.errors)
        self.assertNotIn("phone_number", form.errors)
        kwargs = objects.filter.call_args_list[0].kwargs
        self.assertIn("email__iexact", kwargs)

    @patch("sales_app.views.Users.objects")
    def test_duplicate_phone_rejected_after_normalization(self, objects):
        """The phone lookup uses the +1XXXXXXXXXX storage form, not display form."""
        email_qs = _qs(found=False)
        phone_qs = _qs(found=True)
        zip_qs = _qs(found=False)
        objects.filter.side_effect = [email_qs, phone_qs, zip_qs]

        form = UserForm(_build_post(phone_number="+1 (212) 555-0123"))

        self.assertFalse(form.is_valid())
        self.assertIn("phone_number", form.errors)
        phone_call = objects.filter.call_args_list[1]
        self.assertEqual(phone_call.kwargs.get("phone_number"), "+12125550123")

    @patch("sales_app.views.Users.objects")
    def test_padded_zip_collides_with_truncated_stored_zip(self, objects):
        """EXSTNGIMPL-323: 01720 must match a legacy row stored as 1720."""
        email_qs = _qs(found=False)
        phone_qs = _qs(found=False)
        zip_qs = _qs(found=True)
        objects.filter.side_effect = [email_qs, phone_qs, zip_qs]

        form = UserForm(_build_post(zip_code="01720"))

        self.assertFalse(form.is_valid())
        self.assertIn("zip_code", form.errors)
        zip_call = objects.filter.call_args_list[2]
        keys = zip_call.kwargs.get("zip_code__in")
        self.assertIn("1720", keys)
        self.assertIn("01720", keys)
        self.assertNotIn("17200", keys)

    @patch("sales_app.views.Users.objects")
    def test_edit_path_excludes_self(self, objects):
        """EDIT mode with changed phone must exclude self from duplicate lookup."""
        existing_qs = MagicMock(name="existing_qs")
        existing_qs.values_list.return_value.first.return_value = (
            "other@example.com",
            "+19999999999",
        )
        email_qs = _qs(found=False)
        phone_qs = _qs(found=False)
        zip_qs = _qs(found=False)
        objects.filter.side_effect = [existing_qs, email_qs, phone_qs, zip_qs]

        existing = Users(pk=42)
        UserForm(_build_post(), instance=existing).is_valid()

        email_excludes = email_qs.exclude.call_args_list
        self.assertEqual(len(email_excludes), 1, "email branch must call .exclude() exactly once")
        self.assertEqual(email_excludes[0].kwargs.get("pk"), 42)

        phone_excludes = phone_qs.exclude.call_args_list
        self.assertEqual(len(phone_excludes), 1, "phone branch must call .exclude() exactly once")
        self.assertEqual(phone_excludes[0].kwargs.get("pk"), 42)

        zip_excludes = zip_qs.exclude.call_args_list
        self.assertEqual(len(zip_excludes), 1, "zip branch must call .exclude() exactly once")
        self.assertEqual(zip_excludes[0].kwargs.get("pk"), 42)

    @patch("sales_app.views.Users.objects")
    def test_edit_unchanged_phone_skips_dedup_when_shared(self, objects):
        """EDIT with unchanged phone/email must not block on another client's match."""
        existing_qs = MagicMock(name="existing_qs")
        existing_qs.values_list.return_value.first.return_value = (
            "alice.tester@example.com",
            "+12125550123",
        )
        zip_qs = _qs(found=False)
        objects.filter.side_effect = [existing_qs, zip_qs]

        existing = Users(pk=42)
        form = UserForm(_build_post(), instance=existing)

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(objects.filter.call_count, 2)

    def test_check_email_phone_duplicates_unchanged_phone_on_edit(self):
        with patch("sales_app.views.Users.objects") as objects:
            existing_qs = MagicMock(name="existing_qs")
            existing_qs.values_list.return_value.first.return_value = (
                None,
                "+17045022929",
            )
            objects.filter.return_value = existing_qs

            errors = _check_email_phone_duplicates(
                "",
                "+17045022929",
                exclude_user_id=284646,
            )

        self.assertEqual(errors, [])

    def test_check_name_address_zip_duplicates_uses_aliases(self):
        with patch("sales_app.views.Users.objects") as objects:
            objects.filter.return_value = _qs(found=True)
            errors = _check_name_address_zip_duplicates(
                "Alice", "Tester", "1 Test Way", "01720"
            )
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0][0], "zip_code")
        kwargs = objects.filter.call_args.kwargs
        self.assertIn("1720", kwargs["zip_code__in"])
        self.assertIn("01720", kwargs["zip_code__in"])

    @patch("sales_app.views.Users.objects")
    def test_blank_email_skips_lookup(self, objects):
        """Empty email must not produce a phantom WHERE email = '' lookup."""
        objects.filter.return_value = _qs(found=False)

        form = UserForm(_build_post(email=""))
        form.is_valid()

        self.assertEqual(
            len(objects.filter.call_args_list),
            2,
            "exactly two filter() calls expected (phone + zip branches)",
        )
        for call in objects.filter.call_args_list:
            self.assertNotIn("email__iexact", call.kwargs)
        self.assertIn("phone_number", objects.filter.call_args_list[0].kwargs)
        self.assertIn("zip_code__in", objects.filter.call_args_list[1].kwargs)

    @patch("sales_app.views.Users.objects")
    def test_blank_phone_skips_lookup(self, objects):
        """Empty phone_number must not produce a phantom WHERE phone IS NULL lookup."""
        objects.filter.return_value = _qs(found=False)

        form = UserForm(_build_post(phone_number=""))
        form.is_valid()

        self.assertEqual(
            len(objects.filter.call_args_list),
            2,
            "exactly two filter() calls expected (email + zip branches)",
        )
        for call in objects.filter.call_args_list:
            self.assertNotIn("phone_number", call.kwargs)
        self.assertIn("email__iexact", objects.filter.call_args_list[0].kwargs)
        self.assertIn("zip_code__in", objects.filter.call_args_list[1].kwargs)

    @patch("sales_app.views.Users.objects")
    def test_both_collisions_report_both_fields(self, objects):
        """If email AND phone both collide, both errors surface in one validation pass."""
        email_qs = _qs(found=True)
        phone_qs = _qs(found=True)
        zip_qs = _qs(found=False)
        objects.filter.side_effect = [email_qs, phone_qs, zip_qs]

        form = UserForm(_build_post())

        self.assertFalse(form.is_valid())
        self.assertIn("email", form.errors)
        self.assertIn("phone_number", form.errors)
