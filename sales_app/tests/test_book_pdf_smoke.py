"""Render one real book PDF end to end (ISA-18).

The library upgrade (WeasyPrint 65 -> 70, pypdf 5 -> 6, Pillow 10 -> 13) is the
part of ISA-18 most likely to break something no other test exercises: every
other book test stops at the HTML. This one renders pdf_book.html, hands it to
the production generate_pdf_from_html() with the real book stylesheets, and
then runs the pypdf page-box pass the download view applies.

The stylesheets are served from static/ on disk instead of over HTTP: the
production code builds their URLs from the request, so the fake request below
maps /static/... to file:// paths. Font outlining (Ghostscript) is not part of
this test; it is an external binary, not a Python dependency.
"""

import io
from pathlib import Path

from django.conf import settings
from django.template.loader import render_to_string
from django.test import SimpleTestCase
from pypdf import PdfReader

from sales_app.tests.test_book_pack_credentials import context
from sales_app.utils.pdf_box_fixer import fix_pdf_page_boxes
from sales_app.utils.pdf_utils import generate_pdf_from_html

STATIC = Path(settings.BASE_DIR, "static")


class _FileRequest:
    """Stands in for the request generate_pdf_from_html() builds URLs from."""

    def build_absolute_uri(self, path):
        if path.startswith("/static/"):
            return (STATIC / path[len("/static/") :]).as_uri()
        return Path(settings.BASE_DIR).as_uri() + "/"


class BookPdfRendersTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        html = render_to_string("pdf_book.html", context())
        cls.pdf = generate_pdf_from_html(
            html,
            ["pdf.component.css", "book-generation/pdf.book.css"],
            _FileRequest(),
            "pdf-container",
        )

    def test_it_is_a_pdf_with_the_book_pages(self):
        self.assertTrue(self.pdf.startswith(b"%PDF-"))
        pages = PdfReader(io.BytesIO(self.pdf)).pages
        self.assertGreaterEqual(len(pages), 5, "the book rendered too few pages")

    def test_the_client_name_is_in_the_text(self):
        reader = PdfReader(io.BytesIO(self.pdf))
        text = " ".join(page.extract_text() or "" for page in reader.pages)
        self.assertIn("DEMO", text.upper())

    def test_the_page_box_pass_still_produces_a_readable_pdf(self):
        fixed = fix_pdf_page_boxes(self.pdf)
        reader = PdfReader(io.BytesIO(fixed))
        self.assertEqual(len(reader.pages), len(PdfReader(io.BytesIO(self.pdf)).pages))
