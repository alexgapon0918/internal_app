"""ISA-15 -- misleading and unsubstantiated claims stay out of print copy.

The due-diligence audit found printed claims that are UDAAP or advertising
risks: blanket approval ("All Scores Accepted"), tax claims ("fully tax
deductible", "tax-free"), unverifiable track-record stats ("25 YRS",
"2,000+ Closed loans", "21+ states") and skipped mortgage payments plus the
client's own escrow refund added up as a "Total Cash Benefit". They are gone;
this suite fails if any of them comes back, in a template, in print_copy.py,
or in what a print document renders for any client type.

The MERS / VA / FHA lender badge stays (OM Mortgage is VA- and FHA-approved;
ISA-15 Decisions) and is not banned here.

SimpleTestCase: renders against the hand-built context from
test_book_pack_credentials, never touches the database.
"""

import re
from pathlib import Path

from django.conf import settings
from django.template.loader import render_to_string
from django.test import SimpleTestCase

from sales_app.client_types import LEVEL_IRRRL
from sales_app.print_copy import build_print_copy_context
from sales_app.tests.test_book_pack_credentials import ALL_LEVELS, context
from sales_app.tila_example import build_tila_example

BASE = Path(settings.BASE_DIR)
TEMPLATES = BASE / "templates"
PRINT_COPY = BASE / "sales_app" / "print_copy.py"

# Matched case-insensitively, after HTML tags are stripped and whitespace is
# collapsed, so "Closed<br>loans" or a line-wrapped phrase is still caught.
BANNED = (
    "all scores accepted",
    "fully tax deductible",
    "tax-free",
    "tax free",
    "25 yrs industry experience",
    "2,000+ closed loans",
    "21+ states",
    "total cash benefit",
    "cash benefit analysis",
)

# Every client-facing print document the book pack renders.
PRINT_DOCUMENTS = (
    "pdf_book.html",
    "pdf_short_book.html",
    "pdf_irrrl.html",
    "one_pagers.html",
    "rebuttals.html",
    "second_letter.html",
    "third_letter.html",
    "fourth_letter.html",
    "fifth_letter.html",
)

_TAG = re.compile(r"<[^>]+>")
_TEMPLATE_TAG = re.compile(r"{%.*?%}|{{.*?}}|{#.*?#}", re.DOTALL)
_SPACE = re.compile(r"\s+")


def _text(html):
    text = _TAG.sub(" ", html).replace("\xa0", " ").replace("&nbsp;", " ")
    return _SPACE.sub(" ", text).lower()


def _hits(text):
    return [phrase for phrase in BANNED if phrase in text]


class SourceTests(SimpleTestCase):
    def test_no_template_carries_a_banned_phrase(self):
        offenders = {}
        for path in sorted(TEMPLATES.rglob("*.html")):
            source = path.read_text(encoding="utf-8")
            # Template tags and comments out first: a comment never renders,
            # and "{{ x }} YRS" style markup cannot glue words into a phrase.
            hits = _hits(_text(_TEMPLATE_TAG.sub(" ", source)))
            if hits:
                offenders[str(path.relative_to(TEMPLATES))] = hits
        self.assertEqual(offenders, {})

    def test_print_copy_carries_no_banned_phrase(self):
        self.assertEqual(_hits(_text(PRINT_COPY.read_text(encoding="utf-8"))), [])

    def test_print_copy_context_has_no_banned_phrase_for_any_level(self):
        for level in ALL_LEVELS:
            for for_pdf_book in (False, True):
                with self.subTest(level=level, for_pdf_book=for_pdf_book):
                    copy = build_print_copy_context(level, for_pdf_book=for_pdf_book)
                    self.assertEqual(_hits(_text(repr(copy))), [])


class RenderedDocumentTests(SimpleTestCase):
    def test_no_print_document_renders_a_banned_phrase(self):
        for template in PRINT_DOCUMENTS:
            for level in ALL_LEVELS:
                with self.subTest(template=template, level=level):
                    html = render_to_string(
                        template,
                        context(
                            client_level=level,
                            tila_example=build_tila_example(0.0675),
                        ),
                    )
                    self.assertEqual(_hits(_text(html)), [])


class KeptClaimsTests(SimpleTestCase):
    """The decided keeps, so a broad clean-up cannot take them by accident."""

    def test_va_fha_lender_badge_stays_in_the_book(self):
        """The badge the book prints is ribbon.svg ("Logged In MERS® Authorized
        VA & FHA Lender", outlined text), not print_copy's lender_badge, which
        no template renders. It sat in the same box as the removed stats."""
        html = render_to_string(
            "pdf_book.html", context(tila_example=build_tila_example(0.0675))
        )
        self.assertIn("images/ribbon.svg", html)
        self.assertIn("NMLS #1972491", html)

    def test_irrrl_still_shows_its_figures(self):
        html = _text(
            render_to_string("pdf_irrrl.html", context(client_level=LEVEL_IRRRL))
        )
        self.assertIn("up to two deferred payments", html)
        self.assertIn("escrow refund check", html)
        self.assertIn("estimated closing cost", html)
