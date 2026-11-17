"""One reader for the date columns the pipeline stores as text.

``birth_date`` (YYYYMM), ``original_loan_date`` / ``va_loan_date`` (YYYYMMDD)
and ``purchase_date`` (DD/MM/YYYY, or YYYYMMDD where the dashboard-lockout
backfill wrote it) are CharFields. A pandas float column on the way in leaves
an integral float behind -- ``'196805.0'``, ``'20210514.0'`` -- which is the
same date, not a missing one. Anything that is not a real date comes back None
so the caller's "Unavailable" path runs; nothing here guesses a date.
"""

import re
from datetime import date, datetime
from decimal import Decimal

_FLOAT_TAIL = re.compile(r"(\d+)\.0*")
_ISO = re.compile(r"(\d{4})-(\d{2})(?:-(\d{2}))?")
EARLIEST_YEAR = 1900
LATEST_YEAR = 2100


def date_digits(value, length=8):
    """``'YYYYMMDD'`` (length=8) or ``'YYYYMM'`` (length=6) for a stored date.

    Reads int, Decimal, integral float, ``'20210514'``, ``'20210514.0'``,
    ``'2021-05-14'`` and date/datetime (and the YYYYMM equivalents). A day of
    00 is kept: the credit-side date carries no day. Returns None for anything
    else -- blank, the 0 that stands in for NULL, an impossible month or day,
    a year outside 1900-2100.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, date):  # datetime included
        text = value.strftime("%Y%m%d")[:length] if value.year >= 1000 else ""
    elif isinstance(value, (int, float, Decimal)):
        try:
            if value != int(value):
                return None
        except (ValueError, OverflowError):  # nan, inf
            return None
        text = str(int(value))
    else:
        text = str(value).strip()
        for pattern in (_FLOAT_TAIL, _ISO):
            match = pattern.fullmatch(text)
            if match:
                text = "".join(part or "" for part in match.groups())
                break
    if len(text) != length or not (text.isascii() and text.isdigit()):
        return None
    year, month = int(text[:4]), int(text[4:6])
    day = int(text[6:8]) if length == 8 else 1
    if not EARLIEST_YEAR <= year <= LATEST_YEAR:
        return None
    try:
        date(year, month, day or 1)
    except ValueError:
        return None
    return text


def parse_date(value):
    """A stored YYYYMMDD-like date as a ``date`` (day 00 reads as the 1st), or None."""
    text = date_digits(value)
    if text is None:
        return None
    return date(int(text[:4]), int(text[4:6]), int(text[6:8]) or 1)


def parse_year_month(value):
    """A stored YYYYMM birth month as ``(year, month)``, or None."""
    text = date_digits(value, 6)
    return (int(text[:4]), int(text[4:6])) if text else None


def age_from_birth_month(value):
    """Age today from a stored YYYYMM birth month, or None."""
    parsed = parse_year_month(value)
    if parsed is None:
        return None
    today = date.today()
    return today.year - parsed[0] - (1 if today.month < parsed[1] else 0)


def parse_purchase_date(value):
    """``purchase_date``: the app's own DD/MM/YYYY first, else any shape above."""
    try:
        return parse_date(datetime.strptime(str(value).strip(), "%d/%m/%Y").date())
    except ValueError:
        return parse_date(value)
