"""No client-facing surface may print a password.

EXSTNGIMPL-354, ahead of the OTP cutover (EXSTNGIMPL-273). Once login is a
one-time passcode every password we have printed, emailed or posted is dead
text -- and until then it is a live credential sitting in an inbox or on a
kitchen table.

Rendered, not grepped, because the ticket asks for exactly that: "verified in
rendered output rather than source". A source scan cannot tell a live
`{{ password_database }}` from one inside a comment, and it cannot catch a
surface that reaches the value by another name.

The sentinel is the point. Each surface renders with a password that could not
occur naturally, so a hit is unambiguous -- searching for the word "password"
would miss a bare value printed under a different label, which is the failure
mode that matters: the client does not need the word to use the credential.

The 12 surfaces below are every template that carried a credential pair when
this ticket was opened. Anything added later needs adding here too, which is
what test_no_template_reads_the_password_variable is for -- it reads source on
purpose, as the backstop the rendered tests cannot be.
"""

import re
from pathlib import Path

from django.conf import settings
from django.template.loader import render_to_string
from django.test import SimpleTestCase

SENTINEL = "Zx9-SENTINEL-PASSWORD-7Qk"
USERNAME = "dana.reyes.4242"

# Every client-facing template that printed a credential pair, and the include
# path the loader needs.
CLIENT_FACING = (
    "email_template.html",
    "pdf_book.html",
    "pdf_spread_big.html",
    "rebuttals.html",
    "simple_qr_pdf.html",
    "second_letter.html",
    "third_letter.html",
    "fourth_letter.html",
    "fifth_letter.html",
    "one_pagers.html",
    "pdf.component.html",
    "partials/short_book/cash_available_page.html",
)


class _Person:
    user_id = 4242
    first_name = "dana"
    last_name = "reyes"
    state = "CA"
    zip_code = "92101"
    birth_date = None
    phone_number = "6195550101"


class _Numbers(dict):
    """Any figure these pages ask for, so they render far enough to be checked.

    They are marketing documents full of arithmetic filters -- |sub, |div,
    |floatformat -- and a missing key raises rather than rendering blank. The
    figures are irrelevant here; what matters is reaching the credential block.
    One rather than zero: several pages divide by these, and a zero turns a
    missing key into a ZeroDivisionError, which fails the render for a reason
    that has nothing to do with credentials.
    """

    def __missing__(self, key):
        return 1


class _Copy(dict):
    """Same idea for the print-copy pack: any key, a harmless string."""

    def __missing__(self, key):
        return ""


def _context():
    """Enough for these templates to reach their credential block.

    has_cognito_account True on purpose: that is the branch which printed the
    pair. The False branch shows the no-account CTA, which never had one.
    """
    return {
        "user": _Person(),
        "username_database": USERNAME,
        "password_database": SENTINEL,
        "has_cognito_account": True,
        "calculated_data": {
            "calculatedData": _Numbers(),
            "financialData": _Numbers(),
            "userData": _Numbers(),
        },
        "provenance": _Copy(),
        "print_copy": _Copy(),
        "print_variant": "va",
        "client_type": 1,
        "client_level": 1,
        "payoff_timeline": "11 Years instead of 26",
        "today": None,
        "current_age": 45,
        "rate_difference": 1.25,
        "qr_image_base64": "",
        "full_url": "https://example.test",
    }


class RenderedSurfacesTests(SimpleTestCase):
    def _render(self, template):
        try:
            return render_to_string(template, _context())
        except Exception as exc:  # noqa: BLE001
            self.fail(
                f"{template} did not render, so this test proves nothing "
                f"about it: {exc!r}"
            )

    def test_no_surface_prints_the_password(self):
        for template in CLIENT_FACING:
            with self.subTest(template=template):
                self.assertNotIn(SENTINEL, self._render(template))

    def test_no_surface_prints_the_word_password(self):
        """Weaker than the sentinel check and still worth having: a label with
        no value is a promise the page no longer keeps."""
        for template in CLIENT_FACING:
            with self.subTest(template=template):
                self.assertNotIn("assword", self._render(template))

    def test_the_username_still_reaches_the_client(self):
        """The other half of the change. Dropping both would 'pass' every
        assertion above while leaving the client unable to identify their
        account at all."""
        printed = [t for t in CLIENT_FACING if USERNAME in self._render(t)]
        self.assertGreaterEqual(
            len(printed),
            8,
            f"only {len(printed)} surfaces still show the username: {printed}",
        )

    def test_the_phone_instruction_replaced_it(self):
        """Every surface that shows the username must say how to get in."""
        for template in CLIENT_FACING:
            with self.subTest(template=template):
                html = self._render(template)
                if USERNAME not in html:
                    continue
                self.assertIn("phone number to log in", html)


class TheHintIsNotASecondCredentialTests(SimpleTestCase):
    """Review catch: removing the password left a lopsided credential pair.

    Eight of the edited spots -- all six in one_pagers, one each in
    fourth_letter and second_letter -- were built as two side-by-side boxes:

        [ Your Username:   ]   [ Your Password:  ]
        [ johndoe          ]   [ 606street       ]

    Dropping the password row left the second box holding a value with no
    heading beside one that had both. The replacement is a sentence, not a
    second credential, so it should never have stayed in that slot.

    It is now a sibling of the boxes rather than one of them, carrying
    .cash-login-hint, which the three stylesheets give a full-width basis so
    it wraps onto its own line beneath the username.

    Measured in a browser across all three layouts before this was written:
    the hint sits below the username box, left-aligned with it, and spans the
    group -- including fourth_letter, where the username box is 50% wide and
    the hint still spans 100%.
    """

    TWO_BOX_SURFACES = ("one_pagers.html", "fourth_letter.html", "second_letter.html")

    def test_the_hint_is_never_inside_a_credential_box(self):
        """The defect itself: a .cash-user-group-item whose only content is
        the hint. That is the lone title-less box review saw."""
        import re

        root = Path(settings.BASE_DIR) / "templates"
        offenders = []
        for name in self.TWO_BOX_SURFACES:
            text = (root / name).read_text()
            if re.search(
                r'<div class="cash-user-group-item"[^>]*>\s*'
                r'<p class="cash-user-group-item-value">\s*'
                r'\{% include "partials/_dashboard_login_hint\.html" %\}',
                text,
            ):
                offenders.append(name)
        self.assertEqual(
            offenders,
            [],
            "the hint is back inside a credential box, which leaves the pair "
            f"lopsided: {offenders}",
        )

    @staticmethod
    def _credential_groups(html):
        """Each rendered <div class="cash-user-group"> block, brace-matched.

        Scoped by STRUCTURE, not by file. second_letter carries a second hint
        in .letter-top-wrapper -- a plain stacked block that was never a
        two-box pair, needs no class, and must not be flagged. A file-wide
        search reported it as an offender; this does not.
        """
        blocks, i = [], 0
        while True:
            start = html.find('<div class="cash-user-group"', i)
            if start == -1:
                return blocks
            depth, j = 0, start
            while j < len(html):
                if html.startswith("<div", j):
                    depth += 1
                elif html.startswith("</div>", j):
                    depth -= 1
                    if depth == 0:
                        blocks.append(html[start : j + 6])
                        break
                j += 1
            i = j + 1

    def test_no_hint_in_a_group_renders_without_the_class(self):
        """Rendered, and structural: inside a credential group the hint must
        carry cash-login-hint, or it lays out as a second column again."""
        for template in self.TWO_BOX_SURFACES:
            with self.subTest(template=template):
                html = render_to_string(template, _context())
                for block in self._credential_groups(html):
                    if "phone number to log in" not in block:
                        continue
                    self.assertIn(
                        "cash-login-hint",
                        block,
                        f"{template}: a hint inside a credential group has no "
                        f"cash-login-hint, so it renders beside the username",
                    )

    def test_no_group_renders_a_box_holding_only_the_hint(self):
        """The defect itself, in rendered output: a credential box whose only
        content is the sentence -- the lone title-less box review saw."""
        import re

        for template in self.TWO_BOX_SURFACES:
            with self.subTest(template=template):
                html = render_to_string(template, _context())
                for block in self._credential_groups(html):
                    boxes = re.findall(
                        r'<div class="cash-user-group-item".*?</div>',
                        block,
                        re.S,
                    )
                    for box in boxes:
                        if "phone number to log in" in box:
                            self.assertIn(
                                "Username",
                                box,
                                f"{template}: a credential box holds only the "
                                f"login hint, with no heading",
                            )

    def test_every_stylesheet_gives_the_hint_its_own_line(self):
        """Without the rule the class is inert and the sentence returns to the
        second column -- the markup alone does not fix the layout."""
        for sheet in ("one-page", "fourth-letter", "second-letter"):
            with self.subTest(sheet=sheet):
                css = (
                    Path(settings.BASE_DIR)
                    / "static/css/book-generation"
                    / f"{sheet}.book.css"
                ).read_text()
                self.assertIn(".cash-login-hint", css)

    def test_the_row_layouts_are_allowed_to_wrap(self):
        """flex-basis: 100% does nothing in a nowrap row -- the sentence would
        be squeezed into a second column instead of dropping below it. The
        column layout (second-letter) needs no wrap and is not checked."""
        for sheet in ("one-page", "fourth-letter"):
            with self.subTest(sheet=sheet):
                css = (
                    Path(settings.BASE_DIR)
                    / "static/css/book-generation"
                    / f"{sheet}.book.css"
                ).read_text()
                group = css.split(".cash-text-wrapper .cash-user-group {")[1]
                self.assertIn("flex-wrap: wrap", group.split("}")[0])


class SourceBackstopTests(SimpleTestCase):
    """What the rendered tests cannot see: a surface nobody listed.

    Deliberately a source scan. The rendered tests only cover templates this
    ticket knew about; this one covers the ones it did not.
    """

    EXEMPT = {
        # The rep's own login form: the rep's password, not a client's.
        # user_detail.html was exempt until ISA-11 removed the client password
        # from the rep's screen too; it is scanned like everything else now.
        "login.html",
        # The replacement copy itself.
        "_dashboard_login_hint.html",
    }

    def test_no_template_reads_the_password_variable(self):
        offenders = []
        root = Path(settings.BASE_DIR) / "templates"
        for path in sorted(root.rglob("*.html")):
            if path.name in self.EXEMPT:
                continue
            text = path.read_text(errors="replace")
            if re.search(r"\{\{\s*password_database", text):
                offenders.append(str(path.relative_to(root)))
        self.assertEqual(
            offenders,
            [],
            "these templates still print a client password:\n" + "\n".join(offenders),
        )

    def test_no_credential_merge_token_survives(self):
        """The mail path's old %%Password%% token, including inside comments --
        a grep audit still finds one there, and someone can still uncomment it."""
        offenders = []
        root = Path(settings.BASE_DIR) / "templates"
        for path in sorted(root.rglob("*.html")):
            text = path.read_text(errors="replace")
            if "%Password%" in text:
                offenders.append(str(path.relative_to(root)))
        self.assertEqual(offenders, [], f"merge token survives in: {offenders}")


# --------------------------------------------------------------------------
# ISA-10: the export commands.
#
# Everything above covers templates. These cover the management commands that
# wrote client credentials to CSV files, to the Bonzo CRM, or base64-encoded
# into a `register?qr=` URL. Each command runs end to end on a fixture client
# and its whole output is searched for the password that client's address
# would have produced.
# --------------------------------------------------------------------------

import csv  # noqa: E402
import io  # noqa: E402
import os  # noqa: E402
import tempfile  # noqa: E402
from concurrent.futures import Future  # noqa: E402
from unittest import mock  # noqa: E402

from django.core.management import call_command  # noqa: E402
from django.test import TestCase  # noqa: E402

from sales_app.models import PortalLinkToken, Users  # noqa: E402
from sales_app import portal_links  # noqa: E402

FIXTURE_ADDRESS = "884 Flower Fields Ln"
# What the retired generator made of FIXTURE_ADDRESS: the address, lowercased,
# minus street-type words. Spelled out rather than computed so this test keeps
# guarding after the generator itself is deleted (ISA-11).
DERIVED_PASSWORD = "884flowerfields"

COMMANDS_DIR = Path(settings.BASE_DIR) / "sales_app" / "management" / "commands"


def _financial_data(user):
    """Just enough of get_user_financial_data for the three exporters."""
    return {
        "calculated_data": {
            "calculatedData": {
                "totalCurrentBalance": 250000.0,
                "effectiveRateWithGoodLoan": 5.1,
                "currentBlendedRate": 0.071,
                "totalMonthlyPayment": 2400.0,
                "newTotalPaymentGoodLoan": 1900.0,
                "interestWithGoodLoanSavingsApplied": 90000.0,
                "totalInterestToBePaid": 160000.0,
                "totalMonthlySavingsWithTaxes": 500.0,
                "termGoodLoanSavingsApplied": 240,
                "potentialTaxBenefitsStartingFirstYear": 1200.0,
                "totalAvailableCashOut": 40000.0,
                "availableCashOut": 40000.0,
            },
            "userData": {
                "firstName": user.first_name,
                "lastName": user.last_name,
                "address": user.address,
            },
        },
    }


class _InlineExecutor:
    """prep_bonzo's thread pool, run inline: a worker thread opens its own DB
    connection and cannot see this TestCase's uncommitted fixture rows."""

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def submit(self, fn, *args, **kwargs):
        fut = Future()
        fut.set_result(fn(*args, **kwargs))
        return fut


class ExportCommandsPrintNoPasswordTests(TestCase):
    MAILER_COLUMNS = [
        "First Name",
        "Last Name",
        "Full Name",
        "Phone Number",
        "Full Address",
        "Current Balance",
        "Effective Rate",
        "Blended Rate",
        "Monthly Payment Currently",
        "Monthly Payment with Goodloan",
        "Interest Paid with Goodloan",
        "Interest Paid Currently",
        "Monthly Savings",
        "Years Saved",
        "Tax Benefits",
        "Cash Available",
        "Username",
        "Link",
    ]

    def setUp(self):
        self.user = Users.objects.create(
            first_name="Dana",
            last_name="Reyes",
            address=FIXTURE_ADDRESS,
            city="San Diego",
            state="CA",
            zip_code="92101",
            phone_number="6195550101",
            cognito_username="danareyes",
        )
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, self._cwd)
        # The commands import the name at module load; patch where it is used.
        for module in ("run_mailer_clients", "export_users_from_phones", "prep_bonzo"):
            p = mock.patch(
                f"sales_app.management.commands.{module}.get_user_financial_data",
                side_effect=lambda uid, **_kw: _financial_data(
                    Users.objects.get(pk=uid)
                ),
            )
            p.start()
            self.addCleanup(p.stop)
        # _financial_data is only the figures the exporters print, not a full
        # client file, so CALC-09's input check would leave the client out.
        # That check has its own tests (test_input_requirements.MailerTests);
        # here it passes so the printed row can be inspected.
        no_blockers = mock.Mock(**{"blockers_for.return_value": []})
        for target, kwargs in (
            ("run_mailer_clients.blockers_for_mailer", {"return_value": []}),
            ("prep_bonzo.report_for_context", {"return_value": no_blockers}),
        ):
            p = mock.patch(f"sales_app.management.commands.{target}", **kwargs)
            p.start()
            self.addCleanup(p.stop)

    def _write_input(self, name, header, value):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", newline="") as f:
            f.write(f"{header}\n{value}\n")
        return path

    def _read(self, name):
        with open(os.path.join(self.tmp.name, name), newline="") as f:
            text = f.read()
        return text, list(csv.DictReader(io.StringIO(text)))

    def _assert_no_password(self, text, rows):
        self.assertNotIn(DERIVED_PASSWORD, text.lower())
        self.assertNotIn("password", text.lower())
        self.assertNotIn("qr=", text)
        self.assertNotIn("/register", text)
        for row in rows:
            for key in row:
                self.assertNotIn("password", (key or "").lower())

    def _assert_opaque_link(self, link):
        self.assertTrue(link.startswith("https://www.goodloan.ai/signin?t="), link)
        token = link.split("?t=", 1)[1]
        self.assertRegex(token, r"^[A-Za-z0-9_-]{22}$")
        # Nothing about the client rides in the URL.
        for leak in ("dana", "reyes", "884", "flower"):
            self.assertNotIn(leak, link.lower())
        # Stored hashed, not raw, and it resolves to this client only.
        self.assertFalse(PortalLinkToken.objects.filter(token_hash=token).exists())
        resolved = portal_links.resolve_signin_token(token)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved.user_id, self.user.user_id)
        return token

    def test_run_mailer_clients(self):
        path = self._write_input("ids.csv", "user_id", self.user.user_id)
        call_command("run_mailer_clients", user_ids_csv=path, batch="t-mail")
        text, rows = self._read("user_financials2.csv")
        self.assertEqual(len(rows), 1)
        self._assert_no_password(text, rows)
        self.assertEqual(list(rows[0].keys()), self.MAILER_COLUMNS)
        self.assertEqual(
            rows[0]["Full Address"], f"{FIXTURE_ADDRESS}, San Diego, CA 92101"
        )
        self._assert_opaque_link(rows[0]["Link"])
        self.assertEqual(
            PortalLinkToken.objects.get(user_id=self.user.user_id).batch, "t-mail"
        )

    def test_export_users_from_phones(self):
        path = self._write_input("phones.csv", "phone_number", "6195550101")
        call_command("export_users_from_phones", phones_csv=path)
        text, rows = self._read("user_financials_by_phone.csv")
        self.assertEqual(len(rows), 1)
        self._assert_no_password(text, rows)
        self.assertEqual(list(rows[0].keys()), self.MAILER_COLUMNS)
        self._assert_opaque_link(rows[0]["Link"])

    def test_each_mail_run_mints_a_fresh_token(self):
        path = self._write_input("ids.csv", "user_id", self.user.user_id)
        call_command("run_mailer_clients", user_ids_csv=path)
        first = self._read("user_financials2.csv")[1][0]["Link"]
        call_command("run_mailer_clients", user_ids_csv=path)
        second = self._read("user_financials2.csv")[1][0]["Link"]
        self.assertNotEqual(first, second)
        self.assertEqual(
            PortalLinkToken.objects.filter(user_id=self.user.user_id).count(), 2
        )

    def test_prep_bonzo(self):
        path = self._write_input("ids.csv", "user_id", self.user.user_id)
        out = os.path.join(self.tmp.name, "bonzo.csv")
        with mock.patch(
            "sales_app.management.commands.prep_bonzo.ThreadPoolExecutor",
            _InlineExecutor,
        ), mock.patch("sales_app.management.commands.prep_bonzo.connection"):
            call_command("prep_bonzo", input_csv=path, output=out)
        text, rows = self._read("bonzo.csv")
        self.assertEqual(len(rows), 1)
        self._assert_no_password(text, rows)
        # Every other column survives: the username and the flattened figures.
        self.assertEqual(rows[0]["username_database"], "danareyes")
        self.assertEqual(rows[0]["user_id"], str(self.user.user_id))
        self.assertIn("calculated_data_calculatedData_totalCurrentBalance", rows[0])
        self.assertIn("calculated_data_userData_address", rows[0])

    def test_credential_export_command_is_gone(self):
        self.assertFalse((COMMANDS_DIR / "export_user_credentials.py").exists())


class ExportCommandSourceBackstopTests(SimpleTestCase):
    """A command nobody listed above. Source scan on purpose, like
    SourceBackstopTests: it catches a password column or credential URL
    reintroduced in any management command, tested or not."""

    PATTERNS = [
        re.compile(r"generate_password"),
        re.compile(r"password_database"),
        re.compile(r"""["']Password["']"""),
        re.compile(r"password="),
        re.compile(r"register\?qr="),
    ]

    def test_no_command_exports_a_password(self):
        offenders = []
        for path in sorted(COMMANDS_DIR.glob("*.py")):
            text = path.read_text()
            for pattern in self.PATTERNS:
                if pattern.search(text):
                    offenders.append(f"{path.name}: {pattern.pattern}")
        self.assertEqual(offenders, [], "\n".join(offenders))


class NoAddressPasswordGeneratorTests(SimpleTestCase):
    """ISA-11: no code in this repo can produce a password from an address.

    Fingerprints of the retired generator: its name, its fallback setting,
    and two street-type abbreviations from its stop-word set that nothing
    else in the codebase has reason to spell as string literals.
    """

    FINGERPRINTS = (
        "def generate_password",
        "DEFAULT_PASSWORD",
        '"holw"',
        '"crst"',
    )

    def test_generator_is_gone_everywhere(self):
        root = Path(settings.BASE_DIR)
        this_file = Path(__file__).resolve()
        offenders = []
        # The project's own packages only: a local .venv/ would otherwise be
        # scanned too, and third-party code is not ours to police here.
        paths = [
            p
            for top in ("sales_app", "auth_app", "routers", "scripts")
            for p in (root / top).rglob("*.py")
        ]
        for path in sorted(paths):
            if path.resolve() == this_file:
                continue
            text = path.read_text(errors="replace")
            for mark in self.FINGERPRINTS:
                if mark in text:
                    offenders.append(f"{path.relative_to(root)}: {mark}")
        self.assertEqual(offenders, [], "\n".join(offenders))
