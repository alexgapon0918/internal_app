"""The user detail Dashboard block must key off the account, not the level.

EXSTNGIMPL-316. `user_detail.html` gated the whole Dashboard block on
`{% if client_level == 1 or client_level == 2 or client_level == 4 %}`. Level 3
(FHA) was never in that allowlist, and `None` fails the test too, so FHA and
level-NULL clients showed no username or password even when their Cognito
account was perfectly good. Levels 5/6/7 were excluded the same way.

Removing the gate raises the other half of the ticket: where cognito_username is
NULL/empty, `generate_credentials` returns a bare firstnamelastname guess that
Cognito most likely never issued (EXSTNGIMPL-201, ~11K broken logins). The page
must not print that guess as if it were a login.

SimpleTestCase: renders the template against a hand-built context, never touches
the database. Same approach as test_loan_type_copy / test_leftover_debt_copy.
"""

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from sales_app.client_types import (
    LEVEL_CASHOUT,
    LEVEL_CONVENTIONAL,
    LEVEL_DSCR,
    LEVEL_FHA,
    LEVEL_HELOC,
    LEVEL_IRRRL,
    LEVEL_PURCHASE,
)

# Every level the portal stores, plus the two ways a client reaches
# client_level = None: level IS NULL on the newest row, or no row at all.
ALL_LEVELS = [
    LEVEL_CASHOUT,
    LEVEL_IRRRL,
    LEVEL_FHA,
    LEVEL_HELOC,
    LEVEL_DSCR,
    LEVEL_CONVENTIONAL,
    LEVEL_PURCHASE,
    None,
]

STORED_USERNAME = "storedcognitoname"
GUESSED_USERNAME = "fabricatedguess"
PASSWORD = "SamplePassw0rd"

MARKER = "NO DASHBOARD ACCOUNT"


class Blank(dict):
    """Zero for any key not set.

    user_detail.html renders dozens of figures through filters that raise on a
    missing key; this suite only cares about the Dashboard block.
    """

    def __missing__(self, key):
        # user_detail.html iterates `calculatedData.items`; Django tries the
        # dict lookup first, so real dict methods must still raise and fall
        # through to attribute lookup.
        if hasattr(dict, key):
            raise KeyError(key)
        return 0


def context(**overrides):
    base = {
        "user": Blank(user_id=353235, first_name="DEMO", last_name="CLIENT"),
        "client_level": LEVEL_CASHOUT,
        "username_database": STORED_USERNAME,
        "password_database": PASSWORD,
        "has_cognito_account": True,
        "calculated_data": {
            "calculatedData": Blank(),
            "financialData": Blank(),
            "userData": Blank(),
        },
    }
    base.update(overrides)
    return base


class Render(SimpleTestCase):
    def render(self, **overrides):
        return render_to_string("user_detail.html", context(**overrides))


class DashboardCredentialsPerLevelTests(Render):
    """AC: credentials render for every client type, including 3 and NULL."""

    def test_every_level_with_an_account_shows_credentials(self):
        for level in ALL_LEVELS:
            with self.subTest(level=level):
                html = self.render(client_level=level)
                self.assertIn("Dashboard", html)
                self.assertIn(STORED_USERNAME, html)
                self.assertNotIn(PASSWORD, html)  # ISA-11
                self.assertNotIn(MARKER, html)

    def test_fha_client_is_no_longer_hidden(self):
        # jane's reported case: user 353235 is level 3 and showed neither field
        # while neighbouring level-1 users rendered theirs.
        html = self.render(client_level=LEVEL_FHA)
        self.assertIn(STORED_USERNAME, html)
        self.assertNotIn(PASSWORD, html)  # ISA-11

    def test_null_level_client_is_no_longer_hidden(self):
        # The 10,916-user cohort whose newest financial_status row has level
        # IS NULL failed the old allowlist for the same reason.
        html = self.render(client_level=None)
        self.assertIn(STORED_USERNAME, html)
        self.assertNotIn(PASSWORD, html)  # ISA-11

    def test_level_is_not_what_gates_the_block(self):
        """No level renders the marker while an account exists, and none hides
        the marker while one does not — the level must not enter into it."""
        for level in ALL_LEVELS:
            with self.subTest(level=level):
                self.assertNotIn(MARKER, self.render(client_level=level))
                self.assertIn(
                    MARKER,
                    self.render(client_level=level, has_cognito_account=False),
                )


class MissingCognitoAccountTests(Render):
    """AC: never show a fabricated fallback; mark the absence instead."""

    def test_marker_replaces_the_guessed_username(self):
        html = self.render(
            has_cognito_account=False,
            username_database=GUESSED_USERNAME,
        )
        self.assertIn(MARKER, html)
        self.assertNotIn(GUESSED_USERNAME, html)

    def test_password_is_not_left_in_the_page_source(self):
        """The toggle script interpolated password_database outside the block,
        so hiding the field alone would still ship the password in the HTML."""
        html = self.render(
            has_cognito_account=False,
            username_database=GUESSED_USERNAME,
        )
        self.assertNotIn(PASSWORD, html)

    def test_marker_explains_not_to_guess(self):
        html = self.render(has_cognito_account=False)
        self.assertIn("no Cognito username on file", html)

    def test_username_and_password_labels_are_gone(self):
        """Empty Username/Password rows would read as a rendering bug and send
        the rep looking for the values elsewhere."""
        html = self.render(has_cognito_account=False)
        self.assertNotIn(
            '<p class="detail-item-title text-capitalize">Username</p>', html
        )
        self.assertNotIn(
            '<p class="detail-item-title text-capitalize">Password</p>', html
        )

    def test_missing_flag_is_treated_as_no_account(self):
        """A view that never called generate_credentials leaves the flag unset;
        an undefined variable must fail closed, not print an empty login."""
        ctx = context(username_database=GUESSED_USERNAME)
        del ctx["has_cognito_account"]
        html = render_to_string("user_detail.html", ctx)
        self.assertIn(MARKER, html)
        self.assertNotIn(GUESSED_USERNAME, html)


class NoPasswordFieldTests(Render):
    """ISA-11: user_detail renders without a password field, account or not."""

    def test_no_password_row_or_toggle(self):
        for has_account in (True, False):
            with self.subTest(has_cognito_account=has_account):
                html = self.render(has_cognito_account=has_account)
                self.assertNotIn(PASSWORD, html)
                self.assertNotIn("passwordField", html)
                self.assertNotIn("togglePasswordBtn", html)
                self.assertNotIn(
                    '<p class="detail-item-title text-capitalize">Password</p>', html
                )

    def test_username_still_shows_with_an_account(self):
        html = self.render()
        self.assertIn('<p class="detail-item-title text-capitalize">Username</p>', html)
        self.assertIn(STORED_USERNAME, html)

    def test_template_never_reads_the_password_variable(self):
        from pathlib import Path

        from django.conf import settings

        text = (Path(settings.BASE_DIR) / "templates" / "user_detail.html").read_text()
        self.assertNotIn("password_database", text)
