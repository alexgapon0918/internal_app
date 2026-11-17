"""Tests for parsing tradelines out of Pre-Fi's ViabilityReportPDF.

SimpleTestCase: pure text-in/dict-out, no models, no database. See the note
in test_prefi_client.py for why that matters in this checkout.
"""

from pathlib import Path

from django.test import SimpleTestCase

from sales_app.utils.prefi.report import parse_tradelines, tradelines_from_response

FIXTURE = Path(__file__).parent / "fixtures" / "prefi_viability_sample.txt"


class TestParseTradelines(SimpleTestCase):
    def setUp(self):
        self.text = FIXTURE.read_text(encoding="utf-8")
        self.rows = parse_tradelines(self.text)

    def test_finds_every_open_tradeline(self):
        self.assertEqual(len(self.rows), 7)

    def test_closed_accounts_are_skipped(self):
        """A closed account is not a debt."""
        lenders = [r["lender"] for r in self.rows]
        self.assertNotIn("OLD CLOSED CARD", lenders)

    def test_revolving_row_fields(self):
        row = next(r for r in self.rows if r["lender"] == "EXAMPLE CARD SERVICES")
        self.assertEqual(row["section"], "revolving")
        self.assertEqual(row["subtype"], "Credit Card")
        self.assertEqual(row["mask"], "X9968")
        self.assertEqual(row["resp"], "I")
        self.assertEqual(row["opened_year"], 2025)
        self.assertEqual(row["balance"], 1799.0)
        self.assertEqual(row["limit"], 2000.0)
        self.assertEqual(row["payment"], 40.0)

    def test_installment_row_has_limit_column(self):
        """Real-estate/installment rows are BAL LIMIT PAYMENT (no %), not
        BAL PAYMENT -- they DO carry a limit column."""
        row = next(r for r in self.rows if r["lender"] == "EXAMPLE AUTO FINANCE")
        self.assertEqual(row["section"], "installment")
        self.assertEqual(row["balance"], 18500.0)
        self.assertEqual(row["limit"], 25000.0)
        self.assertEqual(row["payment"], 410.0)

    def test_wrapped_row_with_nested_parens_is_reassembled(self):
        """A tradeline split across lines whose subtype has nested parens still
        parses (the ROCKET MORTGAGE / VA (Veteran's Administration) case)."""
        row = next(r for r in self.rows if r["lender"] == "EXAMPLE MORTGAGE LLC")
        self.assertEqual(row["section"], "real_estate")
        self.assertEqual(
            row["subtype"], "Conventional Real Estate Mortgage (First Lien)"
        )
        self.assertEqual(row["mask"], "X1122")
        self.assertEqual(row["balance"], 402199.0)
        self.assertEqual(row["limit"], 450000.0)
        self.assertEqual(row["payment"], 2019.0)

    def test_joint_responsibility_is_captured(self):
        row = next(r for r in self.rows if r["lender"] == "SAMPLE BANK USA")
        self.assertEqual(row["resp"], "J")

    def test_totals_and_column_headers_are_not_tradelines(self):
        for row in self.rows:
            self.assertNotIn(row["lender"], ("Totals", "ACCOUNT"))

    def test_sections_are_all_recognised(self):
        self.assertEqual(
            {r["section"] for r in self.rows},
            {"revolving", "line_of_credit", "real_estate", "installment"},
        )

    def test_empty_text_yields_nothing(self):
        self.assertEqual(parse_tradelines(""), [])


class TestTradelinesFromResponse(SimpleTestCase):
    """Extraction failure must be SOFT -- a rep still gets the other rows."""

    def test_missing_pdf_key_yields_nothing(self):
        self.assertEqual(tradelines_from_response({}), [])

    def test_undecodable_base64_yields_nothing(self):
        self.assertEqual(tradelines_from_response({"ViabilityReportPDF": "!!!"}), [])

    def test_valid_base64_that_is_not_a_pdf_yields_nothing(self):
        self.assertEqual(
            tradelines_from_response({"ViabilityReportPDF": "aGVsbG8gd29ybGQ="}), []
        )
