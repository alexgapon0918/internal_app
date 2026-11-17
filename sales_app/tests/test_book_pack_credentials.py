"""No book-pack artifact may print a login that Cognito never issued.

EXSTNGIMPL-318, the follow-up EXSTNGIMPL-316 deliberately scoped out. 316 gated
three surfaces (`user_detail.html`, `pdf.component.html`, `email_template.html`)
on whether a Cognito account actually exists. The book pack was never
level-gated, so 316 left it alone: it received `has_cognito_account` through
`prepare_book_context` but no template read it, and all ten printed
`{{ username_database }}` unconditionally. Where `cognito_username` is
NULL/empty that value is the name-derived guess from `generate_credentials` --
the same guess that broke ~11K sign-ins in EXSTNGIMPL-201 -- printed into an
artifact a rep hands or mails to the client.

The affected cohort is 207 users of 225,472 (29 Cashout, 178 IRRRL), so all ten
artifacts share one fallback wording via
`partials/credentials/no_account_cta.html` rather than carrying per-artifact
copy.

The fallback is the phone number, not a registration link. goodloan.ai has no
register page: its router redirects /register to /login
(`{path:"register",redirectTo:"/login",pathMatch:"full"}`) and "signup" appears
nowhere in the bundle. A link would have reproduced the EXSTNGIMPL-201 failure
-- sending the client somewhere they cannot get in.

SimpleTestCase: renders each template against a hand-built context, never
touches the database. Same approach as test_client_facing_credentials.
"""

import re

from django.template import engines
from django.template.loader import render_to_string
from django.test import SimpleTestCase

from sales_app.client_types import (
    LEVEL_CASHOUT,
    LEVEL_CONVENTIONAL,
    LEVEL_DSCR,
    LEVEL_FHA,
    LEVEL_HELOC,
    LEVEL_IRRRL,
)
from sales_app.print_copy import build_print_copy_context

# Purchase (level 7) is excluded: require_not_purchase_client blocks the book
# views outright, so no book-pack artifact renders for it.
ALL_LEVELS = [
    LEVEL_CASHOUT,
    LEVEL_IRRRL,
    LEVEL_FHA,
    LEVEL_HELOC,
    LEVEL_DSCR,
    LEVEL_CONVENTIONAL,
    None,
]

# The two levels the audit actually found with no cognito_username: 29 Cashout
# and 178 IRRRL of 225,472 users.
AFFECTED_LEVELS = [LEVEL_CASHOUT, LEVEL_IRRRL]

STORED_USERNAME = "storedcognitoname"
GUESSED_USERNAME = "fabricatedguess"
PASSWORD = "SamplePassw0rd"

# Verbatim from partials/credentials/no_account_cta.html. Asserting on the real
# sentence, not on "goodloan" or the phone number: both already appear all over
# every one of these templates, so a loose check would pass even if the
# fallback branch rendered nothing at all.
FALLBACK_TITLE = "Your dashboard access"
FALLBACK_BODY = (
    "Not set up yet &mdash; call (866) 599-0088 and we&rsquo;ll get you signed in."
)


class Blank(dict):
    """1 for any key not set.

    These templates render hundreds of figures through mathfilters; this suite
    only cares about the login blocks. 1 rather than 0 because several of them
    divide by a figure from this dict, and mathfilters' `div` raises
    ZeroDivisionError rather than swallowing it.
    """

    def __missing__(self, key):
        # Templates iterate `.items` on some of these; Django tries the dict
        # lookup first, so real dict methods must still raise and fall through
        # to attribute lookup.
        if hasattr(dict, key):
            raise KeyError(key)
        return 1


def context(**overrides):
    level = overrides.get("client_level", LEVEL_CASHOUT)
    base = {
        "user": Blank(
            user_id=353235,
            first_name="DEMO",
            last_name="CLIENT",
            address="1 Test St",
            city="Testville",
            state="TX",
            zip_code="70001",
        ),
        "client_level": level,
        "username_database": STORED_USERNAME,
        "password_database": PASSWORD,
        "has_cognito_account": True,
        "financial_status": Blank(),
        "calculated_data": {
            "calculatedData": Blank(),
            "financialData": Blank(),
            "userData": Blank(),
        },
        "current_age": 55,
        "qr_image_base64": "",
        "tick_years": [],
        "tick_years_with_positions": [],
    }
    base.update(build_print_copy_context(level))
    base.update(overrides)
    return base


class BookPackCredentialContract:
    """Shared contract, mixed into one TestCase per gated template.

    A plain mixin, not a TestCase: subclassing SimpleTestCase here would make
    the base collectable and run every test again with no template.
    """

    template = None

    def render(self, **overrides):
        return render_to_string(self.template, context(**overrides))

    def test_stored_login_still_prints_for_every_level(self):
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

    def test_no_account_never_prints_the_guess(self):
        """AC: no artifact prints a username or password unless it came from
        the stored cognito_username."""
        for level in ALL_LEVELS:
            with self.subTest(level=level):
                html = self.render(
                    client_level=level,
                    has_cognito_account=False,
                    username_database=GUESSED_USERNAME,
                )
                self.assertNotIn(GUESSED_USERNAME, html)
                self.assertNotIn(PASSWORD, html)

    def test_affected_levels_specifically(self):
        """The 29 Cashout and 178 IRRRL users the audit found."""
        for level in AFFECTED_LEVELS:
            with self.subTest(level=level):
                html = self.render(
                    client_level=level,
                    has_cognito_account=False,
                    username_database=GUESSED_USERNAME,
                )
                self.assertNotIn(GUESSED_USERNAME, html)
                self.assertIn(FALLBACK_TITLE, html)

    def test_no_account_shows_the_shared_fallback(self):
        """AC: an agreed no-account branch, not a blank gap where the login
        used to be."""
        html = self.render(has_cognito_account=False)
        self.assertIn(FALLBACK_TITLE, html)
        self.assertIn(FALLBACK_BODY, html)

    def test_fallback_is_absent_when_a_login_exists(self):
        html = self.render()
        self.assertNotIn(FALLBACK_TITLE, html)
        self.assertNotIn(FALLBACK_BODY, html)

    def test_missing_flag_is_treated_as_no_account(self):
        """AC: fail closed. A view that never called generate_credentials
        leaves the flag unset; an undefined variable must hide the login rather
        than leak the guess."""
        ctx = context(username_database=GUESSED_USERNAME)
        del ctx["has_cognito_account"]
        html = render_to_string(self.template, ctx)
        self.assertNotIn(GUESSED_USERNAME, html)
        self.assertIn(FALLBACK_TITLE, html)


class OnePagersTests(BookPackCredentialContract, SimpleTestCase):
    template = "one_pagers.html"


class PdfBookTests(BookPackCredentialContract, SimpleTestCase):
    template = "pdf_book.html"


class RebuttalsTests(BookPackCredentialContract, SimpleTestCase):
    template = "rebuttals.html"


class PdfSpreadBigTests(BookPackCredentialContract, SimpleTestCase):
    template = "pdf_spread_big.html"


class SimpleQrPdfTests(BookPackCredentialContract, SimpleTestCase):
    template = "simple_qr_pdf.html"


class SecondLetterTests(BookPackCredentialContract, SimpleTestCase):
    template = "second_letter.html"


class ThirdLetterTests(BookPackCredentialContract, SimpleTestCase):
    template = "third_letter.html"


class FourthLetterTests(BookPackCredentialContract, SimpleTestCase):
    template = "fourth_letter.html"


class FifthLetterTests(BookPackCredentialContract, SimpleTestCase):
    template = "fifth_letter.html"


class ShortBookCashAvailablePageTests(BookPackCredentialContract, SimpleTestCase):
    template = "partials/short_book/cash_available_page.html"


# Every gated site, and how many credential-printing blocks each template holds.
# Matches the EXSTNGIMPL-318 survey; pdf_book has two (the cash-available panel
# and the "ready to get started?" card).
GATED_TEMPLATES = {
    "one_pagers.html": 6,
    "pdf_book.html": 2,
    "fourth_letter.html": 2,
    # EXSTNGIMPL-290 moved the credentials around this letter: page 3's
    # header block became the recipient's name and Client ID, and page 3's
    # scan circle and page 4 carry the pair. Two, as the EXSTNGIMPL-318
    # survey found, in different places.
    "second_letter.html": 2,
    "fifth_letter.html": 1,
    "third_letter.html": 1,
    "rebuttals.html": 1,
    "pdf_spread_big.html": 1,
    "simple_qr_pdf.html": 1,
    "partials/short_book/cash_available_page.html": 1,
    # EXSTNGIMPL-290: the IRRRL cut of the second letter's page 3, whose scan
    # circle carries the pair. Registered here so the fallback guarantee
    # covers it like every other surface that prints credentials.
    "partials/second_letter/irrrl_rate_reduction.html": 1,
    # And the DSCR cut of the same page, whose scan circle carries it too.
    "partials/second_letter/dscr_comparison.html": 1,
}

TAG = re.compile(
    r"\{%\s*(if|elif|else|endif)\b([^%]*)%\}|(username_database|password_database)"
)


class GateStructureTests(SimpleTestCase):
    """Read the templates, not their output.

    Rendering can only prove the branches a given context reaches, and it never
    reaches all of them: one_pagers.html carries six copies of the login block
    behind mutually exclusive {% if %} arms, so no single context renders more
    than five. This walks the if/else structure instead, so a block that no test
    context happens to render still cannot leak a guess.
    """

    def gate_report(self, template_name):
        """(gated, ungated) credential references in the template source."""
        source = engines["django"].get_template(template_name).template.source
        stack = []
        gated = ungated = 0
        for match in TAG.finditer(source):
            kind, expr, ref = match.group(1), match.group(2) or "", match.group(3)
            if ref:
                # Only the TRUE arm of an {% if has_cognito_account %} counts;
                # a reference in the {% else %} would print the guess.
                if any(is_gate and not in_else for is_gate, in_else in stack):
                    gated += 1
                else:
                    ungated += 1
            elif kind == "if":
                stack.append([bool(re.search(r"\bhas_cognito_account\b", expr)), False])
            elif kind in ("elif", "else"):
                if stack:
                    stack[-1][1] = True
            elif kind == "endif":
                if stack:
                    stack.pop()
        return gated, ungated

    def test_no_credential_reference_sits_outside_a_gate(self):
        """AC: no book-pack artifact prints a username or password unless it
        came from the stored cognito_username."""
        for template_name in GATED_TEMPLATES:
            with self.subTest(template=template_name):
                gated, ungated = self.gate_report(template_name)
                self.assertEqual(
                    ungated,
                    0,
                    f"{template_name} has {ungated} credential reference(s) "
                    "outside an {% if has_cognito_account %} gate",
                )
                self.assertGreater(gated, 0)

    def test_every_known_login_block_is_still_present(self):
        """Guards against a gate being deleted along with the block it wrapped,
        which would make the test above pass with nothing left to protect."""
        for template_name, blocks in GATED_TEMPLATES.items():
            with self.subTest(template=template_name):
                source = engines["django"].get_template(template_name).template.source
                self.assertEqual(
                    source.count("{% if has_cognito_account %}"),
                    blocks,
                    f"{template_name} should hold {blocks} gated login block(s)",
                )

    def test_all_templates_share_one_fallback_wording(self):
        """The 207-user cohort does not justify per-artifact copy, so every gate
        renders the same include rather than its own sentence."""
        for template_name, blocks in GATED_TEMPLATES.items():
            with self.subTest(template=template_name):
                source = engines["django"].get_template(template_name).template.source
                self.assertEqual(
                    source.count("partials/credentials/no_account_cta.html"), blocks
                )
