"""Tests for EXSTNGIMPL-274 downloadable PDF filename generation."""

import unittest
from types import SimpleNamespace

from sales_app.utils.pdf_utils import (
    PDF_FILENAME_SUFFIX_BOOK,
    PDF_FILENAME_SUFFIX_PREVIEW,
    PDF_FILENAME_SUFFIX_SHORT_BOOK,
    generate_download_pdf_filename,
    parse_street_address,
    slugify_filename_component,
)


def _user(**kwargs):
    defaults = {
        'first_name': 'Robert',
        'last_name': 'Doe',
        'address': '134 Willow St',
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


class TestSlugifyFilenameComponent(unittest.TestCase):
    def test_strips_apostrophe(self):
        self.assertEqual(slugify_filename_component("O'Brien"), 'obrien')

    def test_transliterates_accents(self):
        self.assertEqual(slugify_filename_component('García'), 'garcia')

    def test_hyphenated_name_joined(self):
        self.assertEqual(slugify_filename_component('Smith-Jones'), 'smithjones')


class TestParseStreetAddress(unittest.TestCase):
    def test_strips_street_type(self):
        self.assertEqual(parse_street_address('134 Willow St'), ('134', 'willow'))

    def test_strips_avenue(self):
        self.assertEqual(parse_street_address('22 Elm Avenue'), ('22', 'elm'))

    def test_drops_apartment(self):
        self.assertEqual(parse_street_address('134 Willow St Apt 3'), ('134', 'willow'))


class TestGenerateDownloadPdfFilename(unittest.TestCase):
    def test_book_example(self):
        filename = generate_download_pdf_filename(_user(), PDF_FILENAME_SUFFIX_BOOK)
        self.assertEqual(filename, 'robert_doe_134_willow_SP.pdf')

    def test_short_book_suffix(self):
        filename = generate_download_pdf_filename(_user(), PDF_FILENAME_SUFFIX_SHORT_BOOK)
        self.assertEqual(filename, 'robert_doe_134_willow_SSP.pdf')

    def test_preview_suffix(self):
        filename = generate_download_pdf_filename(_user(), PDF_FILENAME_SUFFIX_PREVIEW)
        self.assertEqual(filename, 'robert_doe_134_willow_preview.pdf')

    def test_difficult_name_apostrophe(self):
        user = _user(first_name="Patrick", last_name="O'Brien", address='10 Oak Rd')
        filename = generate_download_pdf_filename(user, PDF_FILENAME_SUFFIX_PREVIEW)
        self.assertEqual(filename, 'patrick_obrien_10_oak_preview.pdf')

    def test_difficult_hyphenated_last_name(self):
        user = _user(last_name='Smith-Jones', address='500 Main St')
        filename = generate_download_pdf_filename(user, PDF_FILENAME_SUFFIX_BOOK)
        self.assertEqual(filename, 'robert_smithjones_500_main_SP.pdf')

    def test_difficult_apartment_address(self):
        user = _user(address='134 Willow St Apt 3')
        filename = generate_download_pdf_filename(user, PDF_FILENAME_SUFFIX_BOOK)
        self.assertEqual(filename, 'robert_doe_134_willow_SP.pdf')

    def test_no_double_underscores_when_address_missing(self):
        user = _user(address='')
        filename = generate_download_pdf_filename(user, PDF_FILENAME_SUFFIX_PREVIEW)
        self.assertEqual(filename, 'robert_doe_preview.pdf')
        self.assertNotIn('__', filename)

    def test_no_pdf_pdf_suffix(self):
        filename = generate_download_pdf_filename(_user(), 'preview.pdf')
        self.assertEqual(filename.count('.pdf'), 1)
        self.assertTrue(filename.endswith('.pdf'))
