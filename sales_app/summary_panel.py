"""EXSTNGIMPL-382: the soft pull page's left-hand summary panel, editable in place.

Reps work the soft pull while on the phone with the client. Until this, the
panel's contact details, address, FICO, birth date and spouse name were
read-only there, so a wrong value meant leaving the call's screen to fix it on
the Edit page, or leaving it wrong.

This module is the part that needs no database: what each field accepts, how
it is stored, how it is shown, and which benefit cards a rep may override. The
writes live beside the other soft pull writers in views.py
(apply_soft_pull_user_details, apply_soft_pull_benefit_overrides), because the
duplicate-client checks they must run are there too.

The rules follow save_user_edit_view, which already writes every one of these
columns, so a value accepted here is one the Edit page would accept and the
other way round. Where that view is silent -- email format, state codes, field
lengths -- the column's own limit is the rule: a value the column would
truncate or reject is turned away here, with a message, before anything is
written.
"""

import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from sales_app.date_formats import parse_year_month
from sales_app.models import US_STATES
from sales_app.utils.phone_utils import format_phone_for_storage, validate_phone_number
from sales_app.utils.zip_code import (
    InvalidZipCode,
    format_zip_code,
    parse_zip_for_storage,
)


class SummaryEditError(ValueError):
    """Rejected panel input. The message is shown to the rep; `field` says where."""

    def __init__(self, field, message):
        super().__init__(message)
        self.field = field


# Columns on Users, in the order the panel shows them.
USER_FIELDS = (
    "first_name",
    "last_name",
    "email",
    "phone_number",
    "birth_date",
    "fico",
    "address",
    "city",
    "state",
    "zip_code",
)
# FinancialStatus.wife_husband_names, on the row the page renders.
SPOUSE_FIELD = "spouse_name"
EDITABLE_FIELDS = USER_FIELDS + (SPOUSE_FIELD,)

# Users column limits (models.Users). Nothing in the app checked them, so an
# over-long value reached Postgres and came back as a 500.
MAX_LENGTHS = {
    "first_name": 50,
    "last_name": 50,
    "email": 50,
    "address": 100,
    "city": 50,
}

STATE_CODES = frozenset(code for code, _name in US_STATES)

FICO_MIN, FICO_MAX = 300, 850


def _text(raw):
    return "" if raw is None else str(raw).strip()


def _limited(field, label, text):
    limit = MAX_LENGTHS.get(field)
    if limit and len(text) > limit:
        raise SummaryEditError(field, f"{label} must be {limit} characters or fewer.")
    return text


def _clean_name(field, label):
    def clean(text):
        if not text:
            raise SummaryEditError(field, f"{label} is required.")
        return _limited(field, label, text)

    return clean


def _clean_email(text):
    if not text:
        return None
    _limited("email", "Email", text)
    try:
        validate_email(text)
    except ValidationError:
        raise SummaryEditError(
            "email", "Enter a valid email address, like name@example.com."
        )
    return text


def _clean_phone(text):
    if not text:
        return None
    ok, message = validate_phone_number(text)
    if not ok:
        raise SummaryEditError("phone_number", message)
    return format_phone_for_storage(text)


def _clean_birth_date(text):
    """MM/YYYY in, YYYYMM out -- the form save_user_edit_view stores.

    Required: the Edit page cannot blank it either, and age feeds the term
    and eligibility figures.
    """
    if not text:
        raise SummaryEditError("birth_date", "Birth date is required, as MM/YYYY.")
    try:
        parsed = datetime.datetime.strptime(text, "%m/%Y")
    except ValueError:
        raise SummaryEditError(
            "birth_date", "Enter the birth date as MM/YYYY, for example 04/1968."
        )
    today = datetime.date.today()
    if parsed.year < 1900 or (parsed.year, parsed.month) > (today.year, today.month):
        raise SummaryEditError("birth_date", "That birth date is not possible.")
    return parsed.strftime("%Y%m")


def _clean_fico(text):
    """Required, like the birth date: a blank FICO would change the rate tier."""
    if not text:
        raise SummaryEditError("fico", f"FICO is required ({FICO_MIN}-{FICO_MAX}).")
    if not text.isdigit():
        raise SummaryEditError("fico", "FICO must be a whole number.")
    value = int(text)
    if value < FICO_MIN or value > FICO_MAX:
        raise SummaryEditError(
            "fico", f"FICO score must be between {FICO_MIN} and {FICO_MAX}."
        )
    return value


def _clean_optional(field, label):
    def clean(text):
        return _limited(field, label, text) or None

    return clean


def _clean_state(text):
    if not text:
        return None
    code = text.upper()
    if code not in STATE_CODES:
        raise SummaryEditError("state", "Choose a US state from the list.")
    return code


def _clean_zip(text):
    try:
        return parse_zip_for_storage(text)
    except InvalidZipCode:
        raise SummaryEditError("zip_code", "ZIP code must be exactly 5 digits.")


def _clean_spouse(text):
    return text or None


_CLEANERS = {
    "first_name": _clean_name("first_name", "First name"),
    "last_name": _clean_name("last_name", "Last name"),
    "email": _clean_email,
    "phone_number": _clean_phone,
    "birth_date": _clean_birth_date,
    "fico": _clean_fico,
    "address": _clean_optional("address", "Address"),
    "city": _clean_optional("city", "City"),
    "state": _clean_state,
    "zip_code": _clean_zip,
    SPOUSE_FIELD: _clean_spouse,
}


def clean_user_details(payload):
    """Validate the fields the page sent; return {field: value to store}.

    Only the keys present are checked and returned -- the page sends the
    fields the rep changed, and a missing key means "leave it alone". The
    first bad field raises SummaryEditError and nothing is returned, so a
    rejected edit writes nothing.
    """
    if not isinstance(payload, dict):
        raise SummaryEditError(
            "", "Client details were not sent in a form the server reads."
        )
    unknown = sorted(set(payload) - set(EDITABLE_FIELDS))
    if unknown:
        raise SummaryEditError(unknown[0], "That field cannot be edited here.")
    return {
        field: _CLEANERS[field](_text(payload[field]))
        for field in EDITABLE_FIELDS
        if field in payload
    }


def birth_date_input(stored):
    """YYYYMM -> MM/YYYY, the form the rep types. Anything else comes back as is."""
    parsed = parse_year_month(stored)
    if parsed:
        return f"{parsed[1]:02d}/{parsed[0]}"
    return _text(stored)


def panel_values(user, spouse_name, age):
    """What each row shows, and what its inputs hold, for this client.

    One function for both the first render and the reply to a save, so the
    panel after a save reads exactly as it would after a reload.

    Returns {"inputs": {field: str}, "displays": {row: str}}. Rows are the
    panel's lines: "name" covers first and last, "birth_date" shows the age.
    """
    first = _text(user.first_name)
    last = _text(user.last_name)
    inputs = {
        "first_name": first,
        "last_name": last,
        "email": _text(user.email),
        "phone_number": _text(user.phone_number),
        "birth_date": birth_date_input(user.birth_date),
        "fico": "" if user.fico is None else str(user.fico),
        "address": _text(user.address),
        "city": _text(user.city),
        "state": _text(user.state),
        "zip_code": format_zip_code(user.zip_code),
        SPOUSE_FIELD: _text(spouse_name),
    }
    displays = dict(inputs)
    displays["name"] = f"{first} {last}".strip()
    displays["birth_date"] = f"{age} years" if age else _text(user.birth_date)
    return {"inputs": inputs, "displays": displays}


def audit_text(field, value):
    """A stored value as the rep would read it, for ClientFieldEdit."""
    if value is None:
        return ""
    if field == "birth_date":
        return birth_date_input(value)
    return str(value)


# ---------------------------------------------------------------------------
# Benefit overrides
# ---------------------------------------------------------------------------

# key -> (label, ceiling). The ceiling is there to catch a slipped key, not to
# second-guess the rep: 400 years of time savings or a 90% rate cut is a typo.
BENEFITS = {
    "term_reduction": ("Time Savings", Decimal("50")),
    "payment_reduction": ("Payment Reduction", Decimal("100000")),
    "rate_reduction": ("Rate Reduction", Decimal("20")),
    "tax_difference": ("Tax Difference", Decimal("1000000")),
}


def clean_benefit_overrides(payload):
    """{key: value or None} in, {key: Decimal or None} out. None means reset.

    A benefit is a saving, so it cannot be negative; the cards never show a
    negative figure either (EXSTNGIMPL-325 4b).
    """
    if not isinstance(payload, dict):
        raise SummaryEditError(
            "", "Benefit overrides were not sent in a form the server reads."
        )
    cleaned = {}
    for key, raw in payload.items():
        if key not in BENEFITS:
            raise SummaryEditError(key, "That benefit cannot be overridden.")
        label, ceiling = BENEFITS[key]
        text = _text(raw)
        if not text:
            cleaned[key] = None
            continue
        try:
            value = Decimal(text.replace(",", "").replace("$", "").replace("%", ""))
        except InvalidOperation:
            raise SummaryEditError(key, f"{label} must be a number.")
        if not value.is_finite():
            raise SummaryEditError(key, f"{label} must be a number.")
        if value < 0:
            raise SummaryEditError(key, f"{label} cannot be negative.")
        if value > ceiling:
            raise SummaryEditError(key, f"{label} cannot be more than {ceiling:,}.")
        cleaned[key] = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return cleaned
