"""EXSTNGIMPL-390: program-specific legal disclosures reach only their program.

Three defects on the books' legal page, all in copy rather than arithmetic:

1. The only VA-funding-fee sentence in the program disclosures sat inside
   `{% if print_variant == 'fha' %}`, so FHA clients read about a VA fee and
   VA clients did not.
2. "FHA Loans: ... Mortgage insurance premiums (MIP) apply." had no guard in
   pdf_book.html or the short book, so every client read it.
3. The VA TILA note said the figures assumed a funding-fee waiver, while the
   engine adds the fee to every VA loan unless an exemption is recorded
   (services.va_funding_fee_waived).

SimpleTestCase: these render the partials against the real copy context and
read templates off disk. Nothing touches the database.
"""

from pathlib import Path

from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase

from sales_app.client_types import (
    LEVEL_CONVENTIONAL,
    LEVEL_DSCR,
    LEVEL_FHA,
    LEVEL_IRRRL,
    LEVEL_VA_CASHOUT,
)
from sales_app.print_copy import build_print_copy_context
from sales_app.services import va_funding_fee_waived

TEMPLATES_DIR = Path(__file__).resolve().parents[2] / "templates"

TILA = "partials/print_legal_tila_va_funding_fee.html"
PROGRAM = "partials/print_legal_program_disclosures.html"
SHORT_BOOK_LEGAL = "partials/short_book/legal_disclosure_page.html"

FEE_INCLUDED = (
    "The VA funding fee is included in the quoted loan amount, APR, and payment."
)
FEE_WAIVED = "the VA funding fee has been waived and is not included"
OLD_WAIVER_ASSUMPTION = "Assumes borrower qualifies for a VA funding fee waiver"
FHA_PARAGRAPH = "FHA Loans:"
FHA_MIP = "an upfront premium (UFMIP)"
VA_PARAGRAPH = "VA Loans:"


def _ctx(level, waived=False):
    return build_print_copy_context(
        level, for_pdf_book=True, va_funding_fee_waived=waived
    )


def _render(template, level, waived=False):
    return render_to_string(template, _ctx(level, waived))


def _render_legal_page(level, waived=False):
    request = RequestFactory().get("/")
    ctx = _ctx(level, waived)
    ctx["request"] = request
    return render_to_string(SHORT_BOOK_LEGAL, ctx)


class VaFundingFeeTilaNoteTests(SimpleTestCase):
    def test_va_not_exempt_says_fee_is_included(self):
        for level in (LEVEL_VA_CASHOUT, LEVEL_IRRRL):
            html = _render(TILA, level, waived=False)
            self.assertIn(FEE_INCLUDED, html, f"level {level}")
            self.assertNotIn(FEE_WAIVED, html)
            self.assertNotIn(OLD_WAIVER_ASSUMPTION, html)

    def test_va_exempt_says_fee_was_waived(self):
        html = _render(TILA, LEVEL_VA_CASHOUT, waived=True)
        self.assertIn(FEE_WAIVED, html)
        self.assertNotIn(FEE_INCLUDED, html)
        self.assertNotIn(OLD_WAIVER_ASSUMPTION, html)

    def test_non_va_programs_get_no_funding_fee_note(self):
        for level in (LEVEL_FHA, LEVEL_CONVENTIONAL, LEVEL_DSCR):
            # Even a stray exemption flag on a non-VA client must not print.
            for waived in (False, True):
                html = _render(TILA, level, waived=waived)
                self.assertNotIn("Funding Fee", html, f"level {level}")
                self.assertNotIn("funding fee", html, f"level {level}")


class ProgramDisclosureTests(SimpleTestCase):
    def test_va_gets_va_paragraph_only(self):
        html = _render(PROGRAM, LEVEL_VA_CASHOUT)
        self.assertIn(VA_PARAGRAPH, html)
        self.assertIn("A VA funding fee applies unless the borrower is exempt.", html)
        self.assertNotIn(FHA_PARAGRAPH, html)
        self.assertNotIn("MIP", html)

    def test_fha_gets_mip_wording_and_no_va_fee(self):
        html = _render(PROGRAM, LEVEL_FHA)
        self.assertIn(FHA_PARAGRAPH, html)
        self.assertIn("mortgage insurance premiums (MIP)", html)
        self.assertIn(FHA_MIP, html)
        self.assertIn("an annual premium paid monthly", html)
        self.assertNotIn("VA", html)
        self.assertNotIn("Funding Fee", html)
        self.assertNotIn("funding fee", html)

    def test_conventional_and_dscr_get_neither(self):
        for level in (LEVEL_CONVENTIONAL, LEVEL_DSCR):
            html = _render(PROGRAM, level)
            self.assertNotIn(FHA_PARAGRAPH, html, f"level {level}")
            self.assertNotIn("MIP", html, f"level {level}")
            self.assertNotIn("VA", html, f"level {level}")
            self.assertNotIn("funding fee", html.lower(), f"level {level}")
        self.assertIn("DSCR Loans:", _render(PROGRAM, LEVEL_DSCR))


class ShortBookLegalPageTests(SimpleTestCase):
    """The whole short-book legal page, so a copy left outside the partials
    -- which is what defect 2 was -- shows up as a rendered string."""

    def test_fha_page_has_mip_and_no_va_funding_fee(self):
        html = _render_legal_page(LEVEL_FHA)
        self.assertEqual(html.count(FHA_PARAGRAPH), 1)
        self.assertNotIn("VA Funding Fee", html)
        self.assertNotIn("VA funding fee", html)

    def test_va_page_has_fee_and_no_fha_paragraph(self):
        html = _render_legal_page(LEVEL_VA_CASHOUT)
        self.assertIn(FEE_INCLUDED, html)
        self.assertIn(VA_PARAGRAPH, html)
        self.assertNotIn(FHA_PARAGRAPH, html)
        self.assertNotIn(OLD_WAIVER_ASSUMPTION, html)

    def test_va_exempt_page_says_waived(self):
        html = _render_legal_page(LEVEL_VA_CASHOUT, waived=True)
        self.assertIn(FEE_WAIVED, html)
        self.assertNotIn(FEE_INCLUDED, html)

    def test_conventional_and_dscr_pages_have_neither(self):
        for level in (LEVEL_CONVENTIONAL, LEVEL_DSCR):
            html = _render_legal_page(level)
            self.assertNotIn(FHA_PARAGRAPH, html, f"level {level}")
            self.assertNotIn("(MIP)", html, f"level {level}")
            self.assertNotIn("VA Funding Fee", html, f"level {level}")
            self.assertNotIn("VA funding fee", html, f"level {level}")


class NoUnguardedProgramCopyInBooksTests(SimpleTestCase):
    """pdf_book.html is too large to render from a hand-built context, so its
    legal section is checked as text: the program paragraphs live only in the
    partials now, and the book must not carry its own copy."""

    def test_books_hold_no_inline_program_paragraphs(self):
        for name in ("pdf_book.html", "partials/short_book/legal_disclosure_page.html"):
            text = (TEMPLATES_DIR / name).read_text(encoding="utf-8")
            for phrase in (FHA_PARAGRAPH, "(MIP)", "VA Funding Fee", OLD_WAIVER_ASSUMPTION):
                self.assertNotIn(phrase, text, f"{name} still prints {phrase!r}")
            self.assertIn(PROGRAM, text)
            self.assertIn(TILA, text)


class WaiverFlagTests(SimpleTestCase):
    """The flag the book reads is the engine's own waiver test, and only the
    VA variant can carry it."""

    def test_flag_only_true_for_va(self):
        self.assertTrue(_ctx(LEVEL_VA_CASHOUT, True)["va_funding_fee_waived"])
        self.assertTrue(_ctx(LEVEL_IRRRL, True)["va_funding_fee_waived"])
        self.assertFalse(_ctx(LEVEL_VA_CASHOUT, False)["va_funding_fee_waived"])
        for level in (LEVEL_FHA, LEVEL_CONVENTIONAL, LEVEL_DSCR):
            self.assertFalse(_ctx(level, True)["va_funding_fee_waived"])

    def test_default_is_fee_included(self):
        ctx = build_print_copy_context(LEVEL_VA_CASHOUT, for_pdf_book=True)
        self.assertFalse(ctx["va_funding_fee_waived"])

    def test_engine_waiver_inputs(self):
        # The two financial_status columns prepare_book_context passes in.
        self.assertTrue(va_funding_fee_waived("yes", None))
        self.assertTrue(va_funding_fee_waived(None, "Yes"))
        self.assertFalse(va_funding_fee_waived(None, None))
        self.assertFalse(va_funding_fee_waived("no", "no"))
        self.assertFalse(va_funding_fee_waived("Possible", None))
