"""Parse per-tradeline data out of Pre-Fi's ViabilityReportPDF.

Vendor vocabulary ONLY -- section names and column values as the credit
report prints them. mapping.py owns translation to soft-pull categories.

WHY A PDF: there is no structured tradeline array anywhere in the Pre-Fi
JSON, and the documented ReportText (markdown) is NOT returned for this
account. Verified against a live production response 2026-07-23. If
ReportText is ever enabled, add a markdown path here and demote this one to
a fallback -- markdown is materially more robust than extracted PDF text.

Every failure here is SOFT. A missing key, an undecodable blob, or a layout
we do not recognise yields zero tradelines, never an exception: the rep
still gets the property-derived rows and types the rest. Nothing in this
module may fail a pull that would otherwise have succeeded.
"""

import base64
import io
import logging
import re

logger = logging.getLogger(__name__)

# Section header -> our stable key. OPEN only: a closed account is not a debt.
SECTIONS = {
    "REVOLVING ACCOUNTS (OPEN)": "revolving",
    "LINE OF CREDIT ACCOUNTS (OPEN)": "line_of_credit",
    "REAL ESTATE ACCOUNTS (OPEN)": "real_estate",
    "INSTALLMENT ACCOUNTS (OPEN)": "installment",
    "MISCELLANEOUS ACCOUNTS (OPEN)": "miscellaneous",
}

_MONEY = r"-?[\d,]+(?:\.\d{1,2})?"

# The VALUE TAIL of a tradeline: RESP YEAR BALANCE LIMIT [PCT%] PAYMENT.
# It always sits at the END of the (possibly line-wrapped) tradeline. LIMIT is
# always printed; the PCT% column appears only for revolving accounts. Real
# report columns are BAL LIMIT [%] PAY -- NOT "BAL [LIMIT %] PAY".
_TAIL = re.compile(
    r"(?P<resp>[A-Z])\s+"
    r"(?P<year>\d{4})\s+"
    r"\$(?P<balance>" + _MONEY + r")\s+"
    r"\$(?P<limit>" + _MONEY + r")"
    r"(?:\s+\d+%)?\s+"
    r"\$(?P<payment>" + _MONEY + r")\s*$"
)


def _money(value):
    if value is None:
        return None
    try:
        return float(str(value).replace(",", ""))
    except ValueError:
        return None


def _parse_prefix(prefix):
    """'LENDER (SUBTYPE - MASK)' -> (lender, subtype, mask).

    Uses string scanning, not a regex, so a SUBTYPE with nested parens
    (e.g. "VA Real Estate Mortgage (Veteran's Administration)") is handled. No
    parens -> the whole prefix is the lender.
    """
    prefix = prefix.strip()
    open_i = prefix.find("(")
    if open_i == -1:
        return (prefix or "Unknown Lender"), "", None
    lender = prefix[:open_i].strip() or "Unknown Lender"
    close_i = prefix.rfind(")")
    inner = prefix[open_i + 1:close_i if close_i > open_i else len(prefix)].strip()
    mask = None
    subtype = inner
    dash = inner.rfind(" - ")
    if dash != -1:
        subtype = inner[:dash].strip()
        mask = inner[dash + 3:].strip() or None
    return lender, subtype, mask


def parse_tradelines(text):
    """Extracted report text -> list of tradeline dicts in vendor vocabulary.

    Rows can wrap across several lines in the extracted PDF text, so lines are
    buffered within a section and a row is emitted once the value tail appears.
    """
    rows = []
    section = None
    buffer = ""

    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue

        if line in SECTIONS:
            section, buffer = SECTIONS[line], ""
            continue

        # Any other "... (OPEN)" / "(CLOSED)" account header ends the current
        # section -- this is what excludes every (CLOSED) block. Must be checked
        # BEFORE the generic accumulation, but AFTER SECTIONS so recognised OPEN
        # headers win. Cannot use line.isupper(): wrapped mask lines ("X8991)")
        # and wrapped value lines ("I 2018 $...", whose only letter is the RESP)
        # are all-caps too and would wrongly close the section / drop the row.
        if re.search(r"\((?:OPEN|CLOSED)\)\s*$", line):
            section, buffer = None, ""
            continue

        # The column header sits inside a section and must not close it.
        if line.startswith("ACCOUNT RESP"):
            buffer = ""
            continue

        if section is None:
            continue

        if line.startswith("Totals") or line.startswith("No "):
            buffer = ""
            continue

        # Accumulate until the value tail lands at the end of the buffer.
        buffer = f"{buffer} {line}".strip() if buffer else line
        match = _TAIL.search(buffer)
        if not match:
            continue

        lender, subtype, mask = _parse_prefix(buffer[: match.start()])
        rows.append(
            {
                "section": section,
                "lender": lender,
                "subtype": subtype,
                "mask": mask,
                "resp": match.group("resp"),
                "opened_year": int(match.group("year")),
                "balance": _money(match.group("balance")),
                "limit": _money(match.group("limit")),
                "payment": _money(match.group("payment")),
            }
        )
        buffer = ""

    return rows


def _pdf_text(encoded):
    """base64 PDF -> extracted text, or "" on any failure."""
    if not encoded:
        return ""
    try:
        from pypdf import PdfReader

        raw = base64.b64decode(encoded, validate=True)
        reader = PdfReader(io.BytesIO(raw))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception:
        logger.warning("Could not extract text from ViabilityReportPDF", exc_info=True)
        return ""


def tradelines_from_response(data):
    """Vendor response dict -> tradelines. Never raises.

    NOTE: no production caller -- views.py extracts the text itself and hands
    it to to_soft_pull_rows. Kept for tests and for symmetry with the vendor
    response shape. Do not hang behaviour off this function expecting a real
    pull to reach it.
    """
    return parse_tradelines(_pdf_text((data or {}).get("ViabilityReportPDF")))
