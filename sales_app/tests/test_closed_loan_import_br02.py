"""BR-2 (EXSTNGIMPL-517): de-identified closed-loan tape import.

Small hand-built tapes only. The fake borrower values below ("Jane Doe",
"123-45-6789", ...) exist to prove they are never stored.
"""

import csv
import io
import os
import tempfile
import zipfile
from datetime import date
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import (
    BrokerCompany,
    BrokerRep,
    ClosedLoan,
    LoanImport,
    LoanImportMapping,
)
from sales_app.routing.importer import (
    TapeError,
    import_tape,
    is_pii_column,
    normalize_outcome,
    normalize_product,
    parse_date,
    prepare,
    read_table,
    rematch_review_queue,
)

PII_VALUES = (
    "Jane Doe",
    "123-45-6789",
    "1980-02-03",
    "12 Elm St",
    "555-0100",
    "jane@x.com",
)
HEADER = [
    "Loan Number",
    "Borrower Name",
    "SSN",
    "DOB",
    "Property Street",
    "Phone",
    "Email",
    "LO NMLS",
    "Product",
    "Loan Amount",
    "FICO",
    "LTV",
    "State",
    "County",
    "Zip",
    "Submitted",
    "Funded",
    "Status",
]
MAPPING = {
    "loan_id": "Loan Number",
    "rep_nmls_id": "LO NMLS",
    "product": "Product",
    "amount": "Loan Amount",
    "fico_band": "FICO",
    "ltv_band": "LTV",
    "state": "State",
    "county": "County",
    "zip_code": "Zip",
    "submitted_on": "Submitted",
    "funded_on": "Funded",
    "outcome": "Status",
}


def tape_row(n, nmls="111", funded="2026-03-15", **over):
    row = {
        "Loan Number": f"L{n:04d}",
        "Borrower Name": "Jane Doe",
        "SSN": "123-45-6789",
        "DOB": "1980-02-03",
        "Property Street": "12 Elm St",
        "Phone": "555-0100",
        "Email": "jane@x.com",
        "LO NMLS": nmls,
        "Product": "FHA Cash-Out Refi",
        "Loan Amount": "$310,000.00",
        "FICO": "660-679",
        "LTV": "75-80",
        "State": "TX",
        "County": "Harris County",
        "Zip": "77002",
        "Submitted": "2026-02-01",
        "Funded": funded,
        "Status": "Funded",
    }
    row.update(over)
    return [row[h] for h in HEADER]


def csv_bytes(rows, header=HEADER):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(header)
    writer.writerows(rows)
    return out.getvalue().encode()


def xlsx_bytes(rows, header=HEADER):
    """A minimal .xlsx: header row as shared strings, data as inline strings."""
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"

    def col(i):
        s = ""
        i += 1
        while i:
            i, r = divmod(i - 1, 26)
            s = chr(65 + r) + s
        return s

    shared = "".join(f"<si><t>{h}</t></si>" for h in header)
    cells = [
        '<row r="1">'
        + "".join(f'<c r="{col(i)}1" t="s"><v>{i}</v></c>' for i in range(len(header)))
        + "</row>"
    ]
    for n, row in enumerate(rows, start=2):
        cells.append(
            f'<row r="{n}">'
            + "".join(
                f'<c r="{col(i)}{n}" t="inlineStr"><is><t>{v}</t></is></c>'
                for i, v in enumerate(row)
            )
            + "</row>"
        )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/sharedStrings.xml", f'<sst xmlns="{ns}">{shared}</sst>')
        z.writestr(
            "xl/worksheets/sheet1.xml",
            f'<worksheet xmlns="{ns}"><sheetData>{"".join(cells)}</sheetData></worksheet>',
        )
    return buf.getvalue()


def make_user(username, **extra):
    return get_user_model().objects.create_user(
        username=username, password="x", **extra
    )


class ParsingTests(TestCase):
    def test_pii_columns_are_recognised(self):
        for header in (
            "Borrower Name",
            "First Name",
            "Last Name",
            "SSN",
            "Social Security #",
            "DOB",
            "Date of Birth",
            "Property Street",
            "Street Address",
            "Address",
            "Phone",
            "Cell",
            "Email",
            "Borrower",
            "Co-Borrower",
        ):
            self.assertTrue(is_pii_column(header), header)

    def test_business_columns_are_kept(self):
        for header in (
            "Lender Name",
            "Loan Officer Name",
            "LO NMLS",
            "Loan Amount",
            "County",
            "Borrower FICO",
            "Product",
            "Program Name",
            "Zip",
            "State",
        ):
            self.assertFalse(is_pii_column(header), header)

    def test_products_normalise(self):
        cases = {
            ("FHA Cash-Out Refi", "", ""): "fha_cash_out",
            ("VA Cash Out", "", ""): "va_cash_out",
            ("IRRRL", "VA", ""): "va_irrrl",
            ("Conventional", "Conv 30", "Cash-out refinance"): "conventional_cash_out",
            ("Closed-end second", "", ""): "second_lien",
            ("HELOC", "", ""): "second_lien",
            ("fha_cash_out", "", ""): "fha_cash_out",
            ("FHA Purchase", "", "Purchase"): "other",
            ("Conventional Value Refi", "", ""): "other",
        }
        for args, expected in cases.items():
            self.assertEqual(normalize_product(*args), expected, args)

    def test_outcomes_and_dates(self):
        self.assertEqual(normalize_outcome("Closed"), "funded")
        self.assertEqual(normalize_outcome("Withdrawn"), "withdrawn")
        self.assertEqual(normalize_outcome("Declined"), "denied")
        self.assertIsNone(normalize_outcome("???"))
        self.assertEqual(parse_date("03/15/2026"), date(2026, 3, 15))
        self.assertEqual(parse_date("2026-03-15"), date(2026, 3, 15))
        self.assertEqual(parse_date("46096"), date(2026, 3, 15))  # Excel serial
        self.assertIsNone(parse_date("soon"))

    def test_missing_required_column_is_refused(self):
        header, rows = read_table(csv_bytes([tape_row(1)]), "t.csv")
        mapping = dict(MAPPING, amount="Amount In Dollars")
        with self.assertRaises(TapeError) as ctx:
            prepare(header, rows, mapping)
        self.assertIn("amount", str(ctx.exception))

    def test_mapping_onto_a_pii_column_is_refused(self):
        header, rows = read_table(csv_bytes([tape_row(1)]), "t.csv")
        with self.assertRaises(TapeError):
            prepare(header, rows, dict(MAPPING, county="SSN"))


class ImportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.om = BrokerCompany.objects.create(name="OM Mortgage LLC")
        for n, nmls in enumerate(("111", "222")):
            BrokerRep.objects.create(
                user_id=make_user(f"lo{n}").pk,
                username=f"lo{n}",
                nmls_id=nmls,
                licensed_states=["TX"],
                broker_company=cls.om,
            )

    def run_import(self, rows, filename="tape.csv", data=None):
        data = data if data is not None else csv_bytes(rows)
        header, body = read_table(data, filename)
        return import_tape(prepare(header, body, MAPPING), self.om, file_name=filename)

    def assert_no_pii_stored(self, result):
        stored = repr(list(ClosedLoan.objects.values())) + repr(
            list(LoanImport.objects.values())
        )
        for value in PII_VALUES:
            self.assertNotIn(value, stored)
        self.assertEqual(
            result.dropped_columns,
            ["Borrower Name", "SSN", "DOB", "Property Street", "Phone", "Email"],
        )

    def test_pii_columns_are_dropped_before_storage(self):
        result = self.run_import([tape_row(1), tape_row(2, nmls="222")])
        self.assertEqual(result.rows_accepted, 2)
        self.assert_no_pii_stored(result)
        loan = ClosedLoan.objects.get(source_loan_id="L0001")
        self.assertEqual(loan.product, "fha_cash_out")
        self.assertEqual(loan.amount, Decimal("310000.00"))
        self.assertEqual(loan.county, "Harris")
        self.assertEqual(loan.funded_on, date(2026, 3, 15))
        self.assertEqual(loan.broker_rep.nmls_id, "111")

    def test_xlsx_is_read_the_same_way(self):
        rows = [tape_row(1), tape_row(2, nmls="222")]
        result = self.run_import(rows, "tape.xlsx", xlsx_bytes(rows))
        self.assertEqual(result.rows_accepted, 2)
        self.assert_no_pii_stored(result)

    def test_unmatched_rows_go_to_the_review_queue(self):
        rows = [tape_row(n, nmls="111" if n < 19 else "999") for n in range(20)]
        result = self.run_import(rows)
        self.assertEqual(result.rows_unmatched, 1)
        self.assertEqual(result.report["match_rate"], 0.95)
        self.assertEqual(result.report["unknown_loan_officers"], ["999"])
        queued = ClosedLoan.objects.get(broker_rep__isnull=True)
        self.assertEqual(queued.rep_nmls_id, "999")

        BrokerRep.objects.create(
            user_id=make_user("late").pk,
            username="late",
            nmls_id="999",
            broker_company=self.om,
        )
        self.assertEqual(rematch_review_queue(self.om), 1)
        self.assertFalse(ClosedLoan.objects.filter(broker_rep__isnull=True).exists())

    def test_reimporting_the_same_file_creates_no_duplicates(self):
        rows = [tape_row(n) for n in range(5)]
        self.run_import(rows)
        self.run_import(rows)
        self.assertEqual(ClosedLoan.objects.count(), 5)
        self.assertEqual(LoanImport.objects.count(), 2)

    def test_monthly_refresh_replaces_only_its_window(self):
        self.run_import(
            [tape_row(1, funded="2026-01-10"), tape_row(2, funded="2026-02-10")]
        )
        # Next month's file covers Feb 1 to Mar 20; January's loan stays.
        refresh = [
            tape_row(2, funded="2026-02-10", **{"Loan Amount": "320000"}),
            tape_row(3, funded="2026-03-20"),
        ]
        self.run_import(refresh)
        self.assertEqual(
            sorted(ClosedLoan.objects.values_list("source_loan_id", flat=True)),
            ["L0001", "L0002", "L0003"],
        )
        self.assertEqual(
            ClosedLoan.objects.get(source_loan_id="L0002").amount, Decimal("320000.00")
        )

    def test_validation_report_names_lines_and_reasons(self):
        rows = [
            tape_row(1),
            tape_row(2, **{"Loan Amount": "abc"}),
            tape_row(3, **{"State": "ZZ"}),
            tape_row(4, funded=""),
            tape_row(5, **{"Loan Amount": "9000000"}),
            tape_row(6, **{"Submitted": ""}),
            tape_row(1),
            tape_row(7, **{"Status": "???"}),
        ]
        result = self.run_import(rows)
        reasons = {r["line"]: r["reasons"] for r in result.report["rejected"]}
        self.assertEqual(result.rows_accepted, 2)
        self.assertIn("amount is not a number", reasons[3])
        self.assertIn("unknown state", reasons[4])
        self.assertIn("funded loan has no fund date", reasons[5])
        self.assertIn("amount out of range", reasons[6])
        self.assertIn("duplicate loan number in file", reasons[8])
        self.assertIn("unknown outcome", reasons[9])
        self.assertEqual(result.report["warnings"], {"missing submit date": 1})
        self.assert_no_pii_stored(result)


class CommandTests(TestCase):
    def setUp(self):
        self.om = BrokerCompany.objects.create(name="OM Mortgage LLC")
        BrokerRep.objects.create(
            user_id=make_user("lo1").pk,
            username="lo1",
            nmls_id="111",
            broker_company=self.om,
        )
        fd, self.path = tempfile.mkstemp(suffix=".csv")
        with os.fdopen(fd, "wb") as fh:
            fh.write(csv_bytes([tape_row(1), tape_row(2)]))

    def tearDown(self):
        os.remove(self.path)

    def test_command_saves_mapping_and_reports_dropped_columns(self):
        out = StringIO()
        args = [f"--map={k}={v}" for k, v in MAPPING.items()]
        call_command(
            "import_closed_loans",
            self.path,
            "--company",
            "OM Mortgage LLC",
            "--mapping",
            "OM tracker",
            "--save-mapping",
            *args,
            stdout=out,
        )
        self.assertIn(
            "Dropped PII columns before storage: Borrower Name, SSN", out.getvalue()
        )
        self.assertIn("2 accepted", out.getvalue())
        self.assertEqual(
            LoanImportMapping.objects.get(name="OM tracker").columns, MAPPING
        )
        # Second run uses the saved mapping alone and replaces the same rows.
        call_command(
            "import_closed_loans",
            self.path,
            "--company",
            "OM Mortgage LLC",
            "--mapping",
            "OM tracker",
            stdout=StringIO(),
        )
        self.assertEqual(ClosedLoan.objects.count(), 2)


@override_settings(SECURE_SSL_REDIRECT=False)
class AdminUploadTests(TestCase):
    def test_admin_upload_imports_and_drops_pii(self):
        om = BrokerCompany.objects.create(name="OM Mortgage LLC")
        BrokerRep.objects.create(
            user_id=make_user("lo1").pk,
            username="lo1",
            nmls_id="111",
            broker_company=om,
        )
        mapping = LoanImportMapping.objects.create(name="OM tracker", columns=MAPPING)
        admin_user = get_user_model().objects.create_superuser(
            username="salvador", password="x", email="s@example.com"
        )
        # The login signal logs access only when DEBUG is off (CI), and the
        # test client sends no IP; the repo's other client tests patch it too.
        debug = patch("auth_app.signals.DEBUG", True)
        debug.start()
        self.addCleanup(debug.stop)
        self.client.force_login(admin_user)
        device = TOTPDevice.objects.create(
            user=admin_user, name="default", confirmed=True
        )
        otp = patch("sales_app.middleware.devices_for_user", return_value=[device])
        otp.start()
        self.addCleanup(otp.stop)
        upload = SimpleUploadedFile("om.csv", csv_bytes([tape_row(1), tape_row(2)]))
        response = self.client.post(
            reverse("admin:sales_app_loanimport_add"),
            {"broker_company": om.pk, "mapping": mapping.pk, "tape": upload},
        )
        self.assertEqual(response.status_code, 302, response.content[:2000])
        self.assertNotIn("two_factor", response["Location"])
        loan_import = LoanImport.objects.get()
        self.assertEqual(loan_import.rows_accepted, 2)
        self.assertEqual(loan_import.uploaded_by_username, "salvador")
        self.assertEqual(ClosedLoan.objects.count(), 2)
        self.assertIn("SSN", loan_import.dropped_columns)
