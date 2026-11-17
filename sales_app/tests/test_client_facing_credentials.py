"""The single-page PDF and the recap email must branch on the account, not the level.

EXSTNGIMPL-316. `pdf.component.html` replaced the login block with a "Check out
our website" message for `client_level == 3`, and `email_template.html` withheld
it for levels 2 and 3 — introduced by 207fa78 (Mar 2025) with no recorded
rationale. Both withheld working logins from FHA clients, and neither asked the
question that actually matters: does a Cognito account exist?

These are client-facing artifacts, so the no-account branch is the plain site
link, not the rep-facing warning the portal shows (see
test_dashboard_credentials). What the three surfaces share is the condition: none
of them ever prints the bare firstnamelastname guess `generate_credentials`
returns when cognito_username is NULL/empty (EXSTNGIMPL-201, ~11K broken logins).

SimpleTestCase: renders against a hand-built context, never touches the database.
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


class Blank(dict):
    """Zero for any key not set. See test_loan_type_copy for why."""

    def __missing__(self, key):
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
        "financial_status": Blank(),
        "calculated_data": {
            "calculatedData": Blank(),
            "financialData": Blank(),
            "userData": Blank(),
        },
    }
    base.update(overrides)
    return base


class CredentialSurfaceContract:
    """Shared contract, mixed into one TestCase per template that names a login.

    A plain mixin, not a TestCase: subclassing SimpleTestCase here would make the
    base class collectable and run every test again with no template.
    """

    template = None
    # Copy the template shows in place of the login. Asserting on it rather than
    # on "goodloan.ai" — the domain appears all over both templates, so the loose
    # check would pass even if the fallback branch rendered nothing.
    fallback_copy = None

    def render(self, **overrides):
        return render_to_string(self.template, context(**overrides))

    def test_every_level_with_an_account_gets_the_login(self):
        for level in ALL_LEVELS:
            with self.subTest(level=level):
                html = self.render(client_level=level)
                self.assertIn(STORED_USERNAME, html)
                # EXSTNGIMPL-354: the password is gone from every client-facing
                # surface ahead of the OTP cutover. The username still names the
                # account and is asserted above; the phone-number instruction is
                # what took the password's place.
                self.assertNotIn(PASSWORD, html)
                self.assertIn("phone number to log in", html)

    def test_fha_client_is_no_longer_withheld(self):
        html = self.render(client_level=LEVEL_FHA)
        self.assertIn(STORED_USERNAME, html)
        # EXSTNGIMPL-354: the password is gone from every client-facing
        # surface ahead of the OTP cutover. The username still names the
        # account and is asserted above; the phone-number instruction is
        # what took the password's place.
        self.assertNotIn(PASSWORD, html)
        self.assertIn("phone number to log in", html)

    def test_no_account_never_prints_the_guess(self):
        for level in ALL_LEVELS:
            with self.subTest(level=level):
                html = self.render(
                    client_level=level,
                    has_cognito_account=False,
                    username_database=GUESSED_USERNAME,
                )
                self.assertNotIn(GUESSED_USERNAME, html)
                self.assertNotIn(PASSWORD, html)

    def test_no_account_falls_back_to_the_site_link(self):
        """Client-facing: a dead end reads as a broken document, so still point
        them somewhere real."""
        html = self.render(has_cognito_account=False)
        self.assertIn(self.fallback_copy, html)
        # And that copy must not show up when there IS a login to print.
        self.assertNotIn(self.fallback_copy, self.render())

    def test_missing_flag_is_treated_as_no_account(self):
        ctx = context(username_database=GUESSED_USERNAME)
        del ctx["has_cognito_account"]
        html = render_to_string(self.template, ctx)
        self.assertNotIn(GUESSED_USERNAME, html)


class PdfComponentCredentialTests(CredentialSurfaceContract, SimpleTestCase):
    template = "pdf.component.html"
    fallback_copy = "Check out our website:"


class EmailTemplateCredentialTests(CredentialSurfaceContract, SimpleTestCase):
    template = "email_template.html"
    fallback_copy = "You can find us here:"
