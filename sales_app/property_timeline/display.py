"""Turning timeline data into something a rep can read at a glance.

Everything here is presentation only. Nothing in this module decides whether
two sources agree, which loan is which, or what a number means -- build.py
and reconcile.py own all of that, and this module must never be the reason a
figure changes.

Two rules shape it:

  * A column header already says "Deed" and "Credit bureau", so no cell
    repeats it. Saying it twice costs a rep a beat of reading on every row
    for no information.
  * A field name from the database is not English. `original_loan_date` is
    what the column is called; "Original loan date" is what it means.

Dates go through reconcile's parser, not one of this module's own. If the
page could read a date reconcile could not, it would print two tidy dates
side by side for a pair the system never actually compared -- so there is
one parser, imported, and no second list of formats to drift.
"""

from sales_app.property_timeline.reconcile import parse_date

# Only where sentence-casing the raw key gets it wrong. Everything else falls
# through to _sentence_case, which is why this map stays short.
FIELD_LABELS = {
    "mortgage_rate": "Interest rate",
}

# The vendor's event kinds in the language the sales floor uses. `second`
# stays "Second lien" rather than "HELOC": the kind covers HELOCs,
# down-payment-assistance seconds and credit lines alike, and the event's own
# label line carries which one it actually is.
KIND_LABELS = {
    "purchase": "Bought the home",
    "transfer_in": "Title transfer",
    "sale_out": "Sold the home",
    "prior_owner": "Previous owner",
    "purchase_loan": "Purchase loan",
    "refinance": "Refinanced",
    "second": "Second lien",
}

# What a value IS, so the template does not have to ask what field it came
# from to know how to print it.
FIELD_TYPES = {
    "original_loan_amount": "money",
    "original_loan_date": "date",
    "mortgage_rate": "rate",
}

BLANK = "—"  # em dash


def _sentence_case(key):
    """`original_loan_date` -> `Original loan date`.

    Sentence case, not Title Case: a rep reads the fact column as a phrase,
    and "Original Loan Date" reads like a form field. utils.json_utils
    .humanize_key exists but is Title Case by design for the raw-JSON dump,
    so it is not reused here.
    """
    words = str(key or "").replace("_", " ").strip()
    return words[:1].upper() + words[1:] if words else ""


def field_label(field):
    """A finding's field name as English."""
    return FIELD_LABELS.get(field) or _sentence_case(field)


def kind_label(kind):
    """An event kind as English."""
    return KIND_LABELS.get(kind) or _sentence_case(kind)


def field_type(field):
    """money / date / rate, or "text" when we have no opinion."""
    return FIELD_TYPES.get(field, "text")


def pretty_date(value):
    """`2003-10-03` -> `3 Oct 2003`. Anything unreadable comes back as-is.

    Returning the raw text rather than a blank is the point: a rep who sees
    a value we could not read knows the vendor sent something odd, where a
    blank would read as "no date on file".
    """
    parsed = parse_date(value)
    if parsed is None:
        text = "" if value is None else str(value).strip()
        return text or BLANK
    # %-d is not portable to Windows and this renders in dev there, so the
    # leading zero is stripped by hand instead.
    return "{} {}".format(parsed.day, parsed.strftime("%b %Y"))


def money(value):
    """`409700.0` -> `$409,700`, `-100000` -> `-$100,000`.

    The sign goes OUTSIDE the currency symbol. "$-100,000" is not how anyone
    writes money, and negative equity -- a client underwater -- is precisely
    the figure that must read clearly rather than look like a typo.

    Rounded for display only; the comparison stays exact to the cent.
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return BLANK
    # The sign is decided AFTER rounding, so a figure that rounds to zero
    # does not print as "-$0" -- which reads as a bug rather than a balance.
    body = "{:,.0f}".format(abs(number))
    sign = "-" if number < 0 and body.strip("0,") else ""
    return "{}${}".format(sign, body)


def rate(value):
    """`6.375` -> `6.375%`, `5.75` -> `5.75%`.

    Up to three decimals with trailing zeros trimmed: deeds carry eighths
    (6.375) and the bureau column holds two decimals (6.38). Padding both to
    a fixed width would make a rounding difference look like a real one.
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return BLANK
    return "{}%".format("{:.3f}".format(number).rstrip("0").rstrip("."))


def finding_value(value, field):
    """One cell of the deed-vs-bureau table, printed to suit its field."""
    if value is None or value == "":
        return BLANK
    kind = field_type(field)
    if kind == "money":
        return money(value)
    if kind == "date":
        return pretty_date(value)
    if kind == "rate":
        return rate(value)
    return str(value)
