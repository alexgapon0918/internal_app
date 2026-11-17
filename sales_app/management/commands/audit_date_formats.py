"""Count how the stored date columns are written. Read-only; counts only, no PII.

The engine reads birth_date as YYYYMM, original_loan_date / va_loan_date as
YYYYMMDD and purchase_date as DD/MM/YYYY. A pandas float column on the way in
leaves '196805.0' / '20210514.0', and the dashboard-lockout backfill writes
purchase_date as YYYYMMDD. sales_app.date_formats reads all of those; this
sizes how many rows carry each shape.

Per field, every row falls in exactly one bucket:
  blank            NULL or empty
  valid            the column's own shape (YYYYMM, YYYYMMDD, DD/MM/YYYY)
  float_formatted  a readable date with a float tail ('20210514.0')
  other_format     readable, but another shape (ISO, or YYYYMMDD in purchase_date)
  invalid          not a date at all ('0', '04271216', 'Not Checked')

Usage:
  python manage.py audit_date_formats
"""

import re

from django.core.management.base import BaseCommand

from sales_app.date_formats import date_digits, parse_purchase_date
from sales_app.models import FinancialStatus, Users

_FLOAT_TAIL = re.compile(r"\d+\.0*")
_DAY_FIRST = re.compile(r"\d{1,2}/\d{1,2}/\d{4}")
BUCKETS = ("blank", "valid", "float_formatted", "other_format", "invalid")
FIELDS = (
    ("users.birth_date", Users, "birth_date", 6),
    ("financial_status.original_loan_date", FinancialStatus, "original_loan_date", 8),
    ("financial_status.va_loan_date", FinancialStatus, "va_loan_date", 8),
    ("financial_status.purchase_date", FinancialStatus, "purchase_date", None),
)


def classify(value, length):
    """The bucket for one stored value; ``length`` None means purchase_date."""
    text = "" if value is None else str(value).strip()
    if not text:
        return "blank"
    if length is None:
        readable = parse_purchase_date(text) is not None
        canonical = bool(_DAY_FIRST.fullmatch(text))
    else:
        readable = date_digits(text, length) is not None
        canonical = text.isdigit() and len(text) == length
    if not readable:
        return "invalid"
    if canonical:
        return "valid"
    return "float_formatted" if _FLOAT_TAIL.fullmatch(text) else "other_format"


class Command(BaseCommand):
    help = "Count stored date values per shape (valid / float-formatted / invalid). Read-only."

    def handle(self, *args, **options):
        self.stdout.write("field," + ",".join(BUCKETS) + ",total")
        for label, model, column, length in FIELDS:
            counts = dict.fromkeys(BUCKETS, 0)
            values = model.objects.values_list(column, flat=True)
            for value in values.iterator(chunk_size=5000):
                counts[classify(value, length)] += 1
            row = [str(counts[b]) for b in BUCKETS] + [str(sum(counts.values()))]
            self.stdout.write(label + "," + ",".join(row))
