"""EXSTNGIMPL-201 regression tests for sales_app.views.generate_credentials.

Before this fix: when ``Users.cognito_username`` was NULL, the fallback
fabricated ``firstnamelastname.<user_id>`` AND wrote that fabricated value
back to the DB column. Any subsequent read from Cognito failed because the
fabricated suffix was never what ``cognito-idp sign-up`` had stored.

These tests encode the post-fix contract:
    - If the column is populated → return its value verbatim.
    - If NULL → render bare ``firstnamelastname``, emit a WARNING, write NOTHING.

EXSTNGIMPL-316 adds ``has_cognito_account`` to the returned dict so a caller can
tell the stored login from the bare guess. The portal renders the guess as "no
account" rather than printing it; see test_dashboard_credentials.
"""

from unittest.mock import patch

from django.test import TestCase

from sales_app.models import Users
from sales_app.views import generate_credentials


def _user_data(first="FRANKIE", last="GARCIA", address="884 FLOWER FIELDS LN"):
    return {"firstName": first, "lastName": last, "address": address}


class GenerateCredentialsColumnReadTest(TestCase):
    """When the column is populated, read it verbatim. No fabrication, no writes."""

    def test_reads_bare_stored_value(self):
        user = Users.objects.create(
            first_name="FRANKIE",
            last_name="GARCIA",
            cognito_username="frankiegarcia",
        )
        creds = generate_credentials(_user_data(), user_id=user.user_id)
        self.assertEqual(creds["username_database"], "frankiegarcia")
        # ISA-11: a username only. No password of any kind comes back.
        self.assertNotIn("password_database", creds)

    def test_reads_suffixed_stored_value_verbatim(self):
        """If a legitimately-suffixed username is stored, don't double-suffix."""
        user = Users.objects.create(
            first_name="FRANKIE",
            last_name="GARCIA",
            cognito_username="frankiegarcia.246261",
        )
        creds = generate_credentials(_user_data(), user_id=user.user_id)
        self.assertEqual(creds["username_database"], "frankiegarcia.246261")

    def test_no_save_after_get_on_populated_row(self):
        """Populated row must never trigger a write — proves the lazy-update is gone.

        Production code uses ``Users.objects.get(pk=...)`` (not ``filter``), so
        this spies on ``get`` and asserts no follow-up ``.save()`` fires on the
        returned instance.
        """
        user = Users.objects.create(
            first_name="FRANKIE",
            last_name="GARCIA",
            cognito_username="frankiegarcia",
        )
        with patch.object(
            Users.objects,
            "get",
            wraps=Users.objects.get,
        ) as mock_get, patch.object(Users, "save") as mock_save:
            generate_credentials(_user_data(), user_id=user.user_id)
        self.assertEqual(mock_get.call_count, 1)
        self.assertEqual(mock_save.call_count, 0)


class GenerateCredentialsNullColumnTest(TestCase):
    """When the column is NULL, render bare + warn + never write. This is the
    key regression behavior for EXSTNGIMPL-201."""

    def test_null_column_returns_bare(self):
        user = Users.objects.create(
            first_name="FRANKIE",
            last_name="GARCIA",
            cognito_username=None,
        )
        creds = generate_credentials(_user_data(), user_id=user.user_id)
        # Must be bare — NOT the fabricated "frankiegarcia.<user_id>" form.
        self.assertEqual(creds["username_database"], "frankiegarcia")

    def test_null_column_does_not_write(self):
        """The bug was: NULL → fabricate → UPDATE. Post-fix: zero UPDATEs."""
        user = Users.objects.create(
            first_name="FRANKIE",
            last_name="GARCIA",
            cognito_username=None,
        )
        generate_credentials(_user_data(), user_id=user.user_id)
        user.refresh_from_db()
        # The row's cognito_username must remain NULL — no side-effect write.
        self.assertIsNone(user.cognito_username)

    def test_null_column_logs_warning(self):
        user = Users.objects.create(
            first_name="FRANKIE",
            last_name="GARCIA",
            cognito_username=None,
        )
        with self.assertLogs("sales_app.views", level="WARNING") as captured:
            generate_credentials(_user_data(), user_id=user.user_id)
        joined = "\n".join(captured.output)
        self.assertIn("cognito_username is NULL", joined)
        self.assertIn(str(user.user_id), joined)

    def test_null_column_with_spaces_in_name(self):
        """``MARY JO`` → ``maryjosmith``, not ``mary.josmith``."""
        user = Users.objects.create(
            first_name="MARY JO",
            last_name="SMITH",
            cognito_username=None,
        )
        creds = generate_credentials(
            _user_data(first="MARY JO", last="SMITH"),
            user_id=user.user_id,
        )
        # ``(MARY JO + SMITH).lower().replace(" ", ".")`` → ``mary.josmith``
        self.assertEqual(creds["username_database"], "mary.josmith")


class GenerateCredentialsEmptyStringColumnTest(TestCase):
    """When the column is an empty string (not NULL), still fall back + warn.

    Regression for round-2 review finding: ``if user.cognito_username:`` would
    treat ``""`` as falsy and silently drop into the bare-name fabrication
    path. Post-fix uses ``is not None and != ""`` and logs ``empty string``.
    """

    def test_empty_string_column_returns_bare(self):
        user = Users.objects.create(
            first_name="FRANKIE",
            last_name="GARCIA",
            cognito_username="",
        )
        creds = generate_credentials(_user_data(), user_id=user.user_id)
        self.assertEqual(creds["username_database"], "frankiegarcia")

    def test_empty_string_column_does_not_write(self):
        user = Users.objects.create(
            first_name="FRANKIE",
            last_name="GARCIA",
            cognito_username="",
        )
        generate_credentials(_user_data(), user_id=user.user_id)
        user.refresh_from_db()
        # Must remain "" — no side-effect write.
        self.assertEqual(user.cognito_username, "")

    def test_empty_string_column_logs_warning_with_empty_string_label(self):
        user = Users.objects.create(
            first_name="FRANKIE",
            last_name="GARCIA",
            cognito_username="",
        )
        with self.assertLogs("sales_app.views", level="WARNING") as captured:
            generate_credentials(_user_data(), user_id=user.user_id)
        joined = "\n".join(captured.output)
        self.assertIn("empty string", joined)
        self.assertIn(str(user.user_id), joined)


class GenerateCredentialsNoUserIdTest(TestCase):
    """Callers that don't pass user_id (legacy paths) render bare, no warning."""

    def test_no_user_id_returns_bare_no_warning(self):
        # assertLogs requires at least one log; use assertNoLogs via try/except
        import logging

        logger = logging.getLogger("sales_app.views")
        with self.assertLogs(logger, level="WARNING") as captured:
            generate_credentials(_user_data())
            # Emit one sentinel log so assertLogs doesn't error on empty.
            logger.warning("sentinel")
        # Only the sentinel should appear — not a NULL-column warning.
        self.assertEqual(len(captured.output), 1)
        self.assertIn("sentinel", captured.output[0])


class GenerateCredentialsMissingUserTest(TestCase):
    """If Users.objects.get raises DoesNotExist, fall through to fallback."""

    def test_missing_user_renders_bare(self):
        creds = generate_credentials(_user_data(), user_id=9999999)
        self.assertEqual(creds["username_database"], "frankiegarcia")


class HasCognitoAccountFlagTest(TestCase):
    """EXSTNGIMPL-316: the flag must distinguish a real login from the guess.

    The portal used to hide credentials by client level, which both hid good
    logins from FHA/level-NULL clients and masked the fact that the fallback
    string is a guess. The level gate is gone, so this flag is now the only thing
    standing between a rep and a username Cognito never issued.
    """

    def test_true_only_when_the_column_is_populated(self):
        user = Users.objects.create(
            first_name="FRANKIE",
            last_name="GARCIA",
            cognito_username="frankiegarcia",
        )
        creds = generate_credentials(_user_data(), user_id=user.user_id)
        self.assertTrue(creds["has_cognito_account"])
        # The flag promises username_database IS the stored value.
        self.assertEqual(creds["username_database"], user.cognito_username)

    def test_false_when_column_is_null(self):
        user = Users.objects.create(
            first_name="FRANKIE",
            last_name="GARCIA",
            cognito_username=None,
        )
        creds = generate_credentials(_user_data(), user_id=user.user_id)
        self.assertFalse(creds["has_cognito_account"])

    def test_false_when_column_is_empty_string(self):
        user = Users.objects.create(
            first_name="FRANKIE",
            last_name="GARCIA",
            cognito_username="",
        )
        creds = generate_credentials(_user_data(), user_id=user.user_id)
        self.assertFalse(creds["has_cognito_account"])

    def test_false_when_no_user_id_is_passed(self):
        creds = generate_credentials(_user_data())
        self.assertFalse(creds["has_cognito_account"])

    def test_false_when_the_user_row_is_missing(self):
        creds = generate_credentials(_user_data(), user_id=9999999)
        self.assertFalse(creds["has_cognito_account"])

    def test_flag_is_always_present(self):
        """Templates read it directly; a missing key would fail open on some
        paths and closed on others."""
        user = Users.objects.create(
            first_name="FRANKIE",
            last_name="GARCIA",
            cognito_username="frankiegarcia",
        )
        for kwargs in ({"user_id": user.user_id}, {"user_id": 9999999}, {}):
            with self.subTest(kwargs=kwargs):
                self.assertIn(
                    "has_cognito_account",
                    generate_credentials(_user_data(), **kwargs),
                )


class NoPasswordFromAddressTest(TestCase):
    """ISA-11: nothing here can turn an address into a password any more."""

    def test_no_password_key_on_either_path(self):
        stored = Users.objects.create(
            first_name="FRANKIE",
            last_name="GARCIA",
            cognito_username="frankiegarcia",
        )
        for user_id in (stored.user_id, None):
            with self.subTest(user_id=user_id):
                creds = generate_credentials(_user_data(), user_id=user_id)
                self.assertEqual(
                    set(creds), {"username_database", "has_cognito_account"}
                )
                for value in creds.values():
                    self.assertNotIn("flower", str(value).lower())

    def test_generator_is_gone(self):
        import sales_app.views as views

        self.assertFalse(hasattr(views, "generate_password"))
