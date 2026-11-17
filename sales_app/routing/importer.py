"""Closed-loan tape import, de-identified (BR-2, EXSTNGIMPL-517).

Pilot: Jason exports OM Mortgage's closed loans by loan officer (CSV or XLSX).
Later the same importer takes a wholesale lender's multi-broker tape.

Order of work, so borrower data never reaches storage:
1. Read the header. Any column that looks like borrower PII (name, SSN, DOB,
   street address, phone, email) is dropped right there; only its header is
   kept, for the report. Its values are never copied anywhere.
2. Map the remaining columns to ClosedLoan fields with a saved per-source
   mapping (LoanImportMapping).
3. Validate each row. Rejected rows are reported by line number and reason,
   never by value.
4. Match each row to a BrokerRep by NMLS ID. Unmatched rows are stored with
   no broker_rep: that is the review queue.
5. Replace the company's rows inside the file's date window, so a monthly
   refresh or a repeated upload never duplicates a loan.
6. Rebuild the company's production profiles (BR-3).
"""

import csv
import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree

from django.db import transaction
from django.db.models import Q

from sales_app.models import (
    US_STATE_CODES,
    BrokerRep,
    ClosedLoan,
    Lender,
    LoanImport,
)
from sales_app.routing.profiles import recompute_profiles

#: ClosedLoan fields a tape column can map to. None of them is borrower PII.
FIELDS = (
    "loan_id",
    "rep_nmls_id",
    "lender",
    "product",
    "program",
    "purpose",
    "amount",
    "fico_band",
    "ltv_band",
    "occupancy",
    "state",
    "county",
    "zip_code",
    "submitted_on",
    "locked_on",
    "funded_on",
    "outcome",
)
REQUIRED = ("rep_nmls_id", "product", "amount", "state", "outcome")
DATE_FIELDS = ("submitted_on", "locked_on", "funded_on")
MAX_AMOUNT = Decimal("5000000")

_PII_TOKENS = {"ssn", "dob", "phone", "email", "mobile", "cell", "street", "address"}
#: A "name" column is a borrower's unless it names one of these instead.
_NOT_BORROWER = {
    "lender",
    "company",
    "broker",
    "officer",
    "lo",
    "program",
    "product",
    "investor",
    "county",
    "city",
    "branch",
    "processor",
}


class TapeError(ValueError):
    """The file as a whole can't be imported (unreadable, or a required column
    is missing from the mapping)."""


def _tokens(header):
    return re.findall(r"[a-z0-9]+", (header or "").lower())


def is_pii_column(header):
    """True if a column header looks like borrower PII and must be dropped."""
    tokens = set(_tokens(header))
    text = " ".join(_tokens(header))
    if tokens & _PII_TOKENS or "social" in tokens or "birth" in text:
        return True
    if tokens & {"name", "firstname", "lastname", "fullname"}:
        return not (tokens & _NOT_BORROWER)
    return text in {"borrower", "co borrower", "coborrower", "borrower 1", "borrower 2"}


# --- Reading CSV and XLSX ----------------------------------------------------


def _xlsx_rows(data):
    """Rows of the first worksheet of an .xlsx file, as lists of strings.

    Standard library only (zipfile + ElementTree): the project has no Excel
    dependency and the tape needs only cell values.
    """
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    try:
        book = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise TapeError("The file is not a readable .xlsx workbook.") from exc
    shared = []
    if "xl/sharedStrings.xml" in book.namelist():
        root = ElementTree.fromstring(book.read("xl/sharedStrings.xml"))
        for si in root.findall("m:si", ns):
            shared.append("".join(t.text or "" for t in si.iter(f"{{{ns['m']}}}t")))
    sheets = sorted(
        n for n in book.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n)
    )
    if not sheets:
        raise TapeError("The workbook has no worksheet.")
    root = ElementTree.fromstring(book.read(sheets[0]))
    rows = []
    for row in root.iter(f"{{{ns['m']}}}row"):
        values = {}
        for cell in row.findall("m:c", ns):
            letters = re.match(r"[A-Z]+", cell.get("r", "A"))[0]
            col = 0
            for ch in letters:
                col = col * 26 + ord(ch) - 64
            kind = cell.get("t")
            if kind == "inlineStr":
                value = "".join(t.text or "" for t in cell.iter(f"{{{ns['m']}}}t"))
            else:
                v = cell.find("m:v", ns)
                value = v.text if v is not None and v.text is not None else ""
                if kind == "s" and value:
                    value = shared[int(value)]
            values[col - 1] = value
        if values:
            rows.append([values.get(i, "") for i in range(max(values) + 1)])
    return rows


def read_table(data, filename):
    """(header, rows) from CSV or XLSX bytes. Rows are lists of strings."""
    if filename.lower().endswith(".xlsx"):
        rows = _xlsx_rows(data)
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("latin-1")
        rows = list(csv.reader(io.StringIO(text)))
    rows = [r for r in rows if any((c or "").strip() for c in r)]
    if not rows:
        raise TapeError("The file is empty.")
    header = [(h or "").strip() for h in rows[0]]
    return header, rows[1:]


# --- Parsing values ----------------------------------------------------------


def parse_amount(text):
    try:
        value = Decimal(re.sub(r"[$,\s]", "", text or ""))
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def parse_date(text):
    text = (text or "").strip()
    if not text:
        return None
    if re.fullmatch(r"\d{5}(\.\d+)?", text):  # Excel serial day number
        return date(1899, 12, 30) + timedelta(days=int(float(text)))
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%Y/%m/%d", "%m-%d-%Y"):
        try:
            return datetime.strptime(text.split(" ")[0], fmt).date()
        except ValueError:
            continue
    return None


def normalize_product(product, program="", purpose=""):
    """Map a tape's product text to a ClosedLoan product code."""
    codes = {code for code, _label in ClosedLoan._meta.get_field("product").choices}
    raw = (product or "").strip().lower()
    if raw in codes:
        return raw
    text = " ".join((product or "", program or "", purpose or "")).lower()
    if "irrrl" in text or ("streamline" in text and re.search(r"\bva\b", text)):
        return "va_irrrl"
    if re.search(r"second|2nd|heloc|home equity|\bhel\b|closed.end", text):
        return "second_lien"
    cash = "cash" in text
    if cash and re.search(r"\bva\b", text):
        return "va_cash_out"
    if cash and "fha" in text:
        return "fha_cash_out"
    if cash and re.search(r"conv|conforming|fnma|fhlmc|fannie|freddie", text):
        return "conventional_cash_out"
    return "other"


def normalize_purpose(text):
    t = (text or "").lower()
    if "cash" in t:
        return "cash_out"
    if "purch" in t:
        return "purchase"
    if "refi" in t or "rate" in t or "irrrl" in t or "streamline" in t:
        return "rate_term"
    return ""


def normalize_outcome(text):
    t = (text or "").strip().lower()
    if t in {"funded", "closed", "purchased", "funded/closed", "complete", "completed"}:
        return ClosedLoan.FUNDED
    if t.startswith(("withdr", "cancel")):
        return "withdrawn"
    if t.startswith(("deni", "declin", "reject")):
        return "denied"
    if t.startswith(
        ("in process", "in_process", "active", "pending", "submitted", "locked")
    ):
        return "in_process"
    return None


# --- Import ------------------------------------------------------------------


@dataclass
class Prepared:
    """A tape after PII columns are dropped and columns are mapped."""

    header: list
    rows: list
    dropped: list
    columns: dict  # field -> column index
    unmapped: list = field(default_factory=list)


def prepare(header, rows, mapping):
    """Drop PII columns, then resolve ``mapping`` (field -> header) to indexes.

    PII columns are removed from every row here, before any validation, so no
    later step can see their values.
    """
    dropped = [h for h in header if is_pii_column(h)]
    keep = [i for i, h in enumerate(header) if not is_pii_column(h)]
    header = [header[i] for i in keep]
    rows = [[r[i] if i < len(r) else "" for i in keep] for r in rows]

    lookup = {h.strip().lower(): i for i, h in enumerate(header)}
    columns = {}
    for name in FIELDS:
        source = (mapping or {}).get(name) or name
        idx = lookup.get(str(source).strip().lower())
        if idx is not None:
            columns[name] = idx
    if any(is_pii_column(src) for src in (mapping or {}).values()):
        raise TapeError("The mapping points a field at a borrower PII column.")
    missing = [name for name in REQUIRED if name not in columns]
    if missing:
        raise TapeError(
            "Required column(s) not found in the file: "
            + ", ".join(
                f"{m} (mapped to '{(mapping or {}).get(m, m)}')" for m in missing
            )
        )
    unmapped = [h for i, h in enumerate(header) if i not in columns.values()]
    return Prepared(header, rows, dropped, columns, unmapped)


def _clean_row(values, columns):
    """(fields, errors, warnings) for one row."""
    get = {
        name: (values[i] if i < len(values) else "").strip()
        for name, i in columns.items()
    }
    errors, warnings = [], []

    amount = parse_amount(get.get("amount"))
    if amount is None:
        errors.append("amount is not a number")
    elif amount <= 0 or amount > MAX_AMOUNT:
        errors.append("amount out of range")

    state = get.get("state", "").upper()
    if state not in US_STATE_CODES:
        errors.append("unknown state")

    outcome = normalize_outcome(get.get("outcome"))
    if outcome is None:
        errors.append("unknown outcome")

    dates = {}
    for name in DATE_FIELDS:
        raw = get.get(name, "")
        dates[name] = parse_date(raw)
        if raw and dates[name] is None:
            errors.append(f"{name} is not a date")
    if outcome == ClosedLoan.FUNDED and dates["funded_on"] is None:
        errors.append("funded loan has no fund date")
    if dates["submitted_on"] is None:
        warnings.append("missing submit date")

    if not get.get("rep_nmls_id"):
        errors.append("missing loan officer NMLS ID")

    zip_code = get.get("zip_code", "")[:10]
    fields = {
        "source_loan_id": get.get("loan_id", "")[:64],
        "rep_nmls_id": get.get("rep_nmls_id", "")[:20],
        "lender_name": get.get("lender", ""),
        "product": normalize_product(
            get.get("product"), get.get("program"), get.get("purpose")
        ),
        "program": get.get("program", "")[:40],
        "purpose": normalize_purpose(get.get("purpose") or get.get("product")),
        "amount": amount,
        "fico_band": get.get("fico_band", "")[:20],
        "ltv_band": get.get("ltv_band", "")[:20],
        "occupancy": get.get("occupancy", "")[:20],
        "state": state,
        "county": re.sub(r"\s+county$", "", get.get("county", ""), flags=re.I)[:80],
        "zip_code": zip_code,
        "outcome": outcome,
        **dates,
    }
    return fields, errors, warnings


def window_q(start, end):
    """ClosedLoans whose fund date (or submit date, if unfunded) is in [start, end]."""
    return Q(funded_on__range=(start, end)) | Q(
        funded_on__isnull=True, submitted_on__range=(start, end)
    )


def import_tape(
    prepared,
    broker_company,
    *,
    file_name="",
    mapping=None,
    user=None,
    window=None,
    loan_import=None,
):
    """Store a prepared tape for ``broker_company``; return the LoanImport.

    Rows already stored for the company inside the window (the file's own
    date range unless ``window`` is given) are replaced, so importing the same
    file again, or a monthly refresh, creates no duplicates.
    """
    reps = {
        r.nmls_id: r
        for r in BrokerRep.objects.filter(broker_company=broker_company).exclude(
            nmls_id=""
        )
    }
    lenders = {}
    accepted, rejected, warnings = [], [], {}
    seen_ids = set()
    for line, values in enumerate(prepared.rows, start=2):
        fields, errors, row_warnings = _clean_row(values, prepared.columns)
        loan_id = fields["source_loan_id"]
        if loan_id and loan_id in seen_ids:
            errors.append("duplicate loan number in file")
        if errors:
            rejected.append({"line": line, "reasons": errors})
            continue
        if loan_id:
            seen_ids.add(loan_id)
        for w in row_warnings:
            warnings[w] = warnings.get(w, 0) + 1
        accepted.append(fields)

    dated = [f["funded_on"] or f["submitted_on"] for f in accepted]
    dated = [d for d in dated if d]
    if window is None and dated:
        window = (min(dated), max(dated))

    unknown_nmls = sorted({f["rep_nmls_id"] for f in accepted} - set(reps))
    matched = sum(1 for f in accepted if f["rep_nmls_id"] in reps)
    report = {
        "rows_total": len(prepared.rows),
        "rows_accepted": len(accepted),
        "rows_rejected": len(rejected),
        "rows_unmatched": len(accepted) - matched,
        "match_rate": round(matched / len(accepted), 4) if accepted else None,
        "unknown_loan_officers": unknown_nmls,
        "rejected": rejected[:500],
        "warnings": warnings,
        "dropped_pii_columns": prepared.dropped,
        "unmapped_columns": prepared.unmapped,
    }

    with transaction.atomic():
        loan_import = loan_import or LoanImport()
        loan_import.broker_company = broker_company
        loan_import.mapping = mapping
        loan_import.file_name = file_name[:255]
        loan_import.window_start, loan_import.window_end = window or (None, None)
        loan_import.rows_total = report["rows_total"]
        loan_import.rows_accepted = report["rows_accepted"]
        loan_import.rows_rejected = report["rows_rejected"]
        loan_import.rows_unmatched = report["rows_unmatched"]
        loan_import.dropped_columns = prepared.dropped
        loan_import.report = report
        if user is not None:
            loan_import.uploaded_by_user_id = user.pk
            loan_import.uploaded_by_username = user.get_username()
        loan_import.save()

        if window:
            ClosedLoan.objects.filter(broker_company=broker_company).filter(
                window_q(*window)
            ).delete()
        for f in accepted:
            name = f.pop("lender_name")
            lender = None
            if name:
                if name not in lenders:
                    lenders[name] = Lender.objects.filter(name__iexact=name).first()
                lender = lenders[name]
            ClosedLoan.objects.create(
                broker_company=broker_company,
                broker_rep=reps.get(f["rep_nmls_id"]),
                lender=lender,
                loan_import=loan_import,
                **f,
            )
        recompute_profiles(broker_company)
    return loan_import


def rematch_review_queue(broker_company):
    """Attach queued rows to loan officers added since; returns rows matched."""
    matched = 0
    for rep in BrokerRep.objects.filter(broker_company=broker_company).exclude(
        nmls_id=""
    ):
        matched += ClosedLoan.objects.filter(
            broker_company=broker_company,
            broker_rep__isnull=True,
            rep_nmls_id=rep.nmls_id,
        ).update(broker_rep=rep)
    if matched:
        recompute_profiles(broker_company)
    return matched
