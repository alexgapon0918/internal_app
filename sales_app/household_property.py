"""The house two linked co-borrowers share, kept the same on both files.

A household is two client files, each with its own financial_status. Before
this, a rep who corrected the home value or the mortgage rate on one file had
to make the same correction on the other, and the household view then priced
the pair off two figures for one house.

Only facts about the HOUSE and its loans' TERMS are shared here. Balances and
payments are not, deliberately: each file is its own bureau pull, a median 118
days apart, so the two balances for one joint mortgage disagree for a reason
(EXSTNGIMPL-330), and a joint debt is counted once on the primary. Copying a
balance across would bury that and double the largest number on the page --
rule 2 of the Add co-borrower flow, "the property is shared, the balances are
not".

Linking IS the statement that two files share one house (Salvador,
2026-10-22: "if I link James Smith to Jane Smith then if I change the home
value for James it should change it for Jane too"). An earlier version also
required the two address fields to match, and real pairs whose addresses were
merely written differently -- "Street" against "St", a unit number on one --
silently stopped syncing. The address fields are not consulted.
"""

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from sales_app.completeness.status import RATE_MAX, RATE_MIN
from sales_app.date_formats import date_digits

# Columns copied to the other member when one member's value changes. The
# Edit page, the soft pull page and the household view all write through here.
SHARED_FIELDS = (
    "home_market_value",
    # Moves with home_market_value: "manual" is what makes a typed home value
    # outrank the Pre-Fi AVM, so the copy has to carry it or the partner's
    # figure is stored and then ignored.
    "home_market_value_source",
    "purchase_price",
    "purchase_date",
    "property_taxes",
    "homeowners_insurance_annual",
    "property_tax_exempt",
    "insurance_escrowed",
    "lender",
    "original_loan_amount",
    "original_loan_date",
    "va_loan_date",
    "mortgage_current_rate",
    "mortgage_term_length",
    # NOT mortgage_secondary_number: it is the bureau's count of second liens
    # on ONE person's credit file, and the app reads a count above zero as
    # "this file already carries the second mortgage" (title second mortgage
    # replacement). Copied without the balance -- balances never copy -- it
    # made the other file's second mortgage disappear from its figures.
    "second_mortgage_current_rate",
    "second_mortgage_term_length",
)

# Copied, but not written to the edit log on their own: home_market_value's
# own line already says what changed.
_UNLOGGED = {"home_market_value_source"}

# Filling a blank copies a figure's provenance with it. A rate the pipeline
# manufactured from a median (mortgage_current_rate_imputed) must stay marked
# as manufactured on the file it is copied to, or it reads as a real rate.
_COMPANIONS = {
    "home_market_value": ("home_market_value_source",),
    "mortgage_current_rate": ("mortgage_current_rate_imputed",),
    "original_loan_date": ("original_loan_date_imputed",),
}


@dataclass(frozen=True)
class Editable:
    label: str
    kind: str  # "money", "rate" or "term"
    placeholder: str = ""


# What the household view's Home & mortgage card edits, in the order shown.
# The text and date columns stay on the Edit page, which owns their formats.
EDITABLE = {
    "home_market_value": Editable("Home value", "money", "e.g. 450000"),
    "purchase_price": Editable("Purchase price", "money"),
    "property_taxes": Editable("Property taxes / yr", "money"),
    "homeowners_insurance_annual": Editable("Insurance / yr", "money"),
    "original_loan_amount": Editable("Original loan amount", "money"),
    "mortgage_current_rate": Editable("Mortgage rate", "rate", "e.g. 7.25"),
    "mortgage_term_length": Editable("Mortgage term (months)", "term", "e.g. 360"),
    "second_mortgage_current_rate": Editable("2nd mortgage rate", "rate"),
    "second_mortgage_term_length": Editable("2nd mortgage term (months)", "term"),
}


class PropertyEditError(ValueError):
    """A value the household card cannot store. `field` names its input."""

    def __init__(self, field, message):
        super().__init__(message)
        self.field = field


def snapshot(financial_status):
    """The shared columns as stored, for comparing before and after a save."""
    if financial_status is None:
        return {}
    return {column: getattr(financial_status, column, None) for column in SHARED_FIELDS}


def changes_between(before, after):
    """{column: new value} for each shared column a save actually changed."""
    return {
        column: after.get(column)
        for column in SHARED_FIELDS
        if column in after and before.get(column) != after.get(column)
    }


def copy_to(financial_status, changes, *, note):
    """Write `changes` onto one member's row. Returns edit-log entries.

    Saves only the columns that differ on this row, so copying a value the
    member already holds is not an edit and touches nothing. `note` goes on
    every log entry, to say where the figure came from.
    """
    if financial_status is None or not changes:
        return []
    written = []
    edits = []
    for column, value in changes.items():
        value = canonical(column, value)
        if column not in SHARED_FIELDS or getattr(financial_status, column) == value:
            continue
        if column not in _UNLOGGED:
            edits.append(
                {
                    "field_key": column,
                    "old": getattr(financial_status, column),
                    "new": value,
                    "note": note,
                    "financial_status_id": financial_status.pk,
                }
            )
        setattr(financial_status, column, value)
        written.append(column)
    if written:
        financial_status.save(update_fields=written)
    return edits


# Dates the app stores as YYYYMMDD text. Some production rows hold them as a
# float written out -- "20200910.0" -- which services cannot parse ("Invalid
# original_loan_date string"), so the loan's age and remaining term go
# uncomputed. Found by the first --apply batch of align_household_property on
# 2026-10-22, which compared the raw text, read "20200910" and "20200910.0" as
# a disagreement, and copied the unreadable form over a readable one.
# users.birth_date is YYYYMM text and arrives the same way ("196805.0"); it is
# not a house figure, but backfill_float_dates tidies it with the loan dates.
_DIGIT_DATES = {"original_loan_date": 8, "va_loan_date": 8, "birth_date": 6}
_FLOAT_DATE = re.compile(r"\s*(\d+)\.0+\s*")


def canonical(column, value):
    """`value` in the form the app reads: "20200910.0" -> "20200910".

    Only a real date loses its tail; "199100.0" (month 00) is left as stored,
    since no form of it is a date.
    """
    length = _DIGIT_DATES.get(column)
    if length and isinstance(value, str):
        match = _FLOAT_DATE.fullmatch(value)
        if match and date_digits(match.group(1), length):
            return match.group(1)
    return value


def _value(row, column):
    return canonical(column, getattr(row, column, None))


def unreadable_dates(row):
    """{column: readable form} for each date on `row` stored unreadably."""
    if row is None:
        return {}
    return {
        column: canonical(column, getattr(row, column, None))
        for column in _DIGIT_DATES
        if canonical(column, getattr(row, column, None)) != getattr(row, column, None)
    }


def _blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def blanks_to_fill(target, source):
    """{column: value} that would fill `target`'s blanks from `source`.

    Only where the target is blank and the source is not. Where both files
    hold a figure and the two disagree, neither is touched: which one is right
    is a rep's call, and the household view shows both side by side.
    """
    if target is None or source is None:
        return {}
    fills = {}
    for column in SHARED_FIELDS:
        if column in _UNLOGGED:
            continue
        value = _value(source, column)
        if _blank(getattr(target, column, None)) and not _blank(value):
            fills[column] = value
            for companion in _COMPANIONS.get(column, ()):
                fills[companion] = getattr(source, companion, None)
    return fills


def disagreements(a, b):
    """Shared columns where both files hold a figure and the two differ."""
    if a is None or b is None:
        return []
    return [
        column
        for column in SHARED_FIELDS
        if column not in _UNLOGGED
        and not _blank(getattr(a, column, None))
        and not _blank(getattr(b, column, None))
        and _value(a, column) != _value(b, column)
    ]


def write(financial_status, values, *, note):
    """Write `values` onto one row; return edit-log entries for what changed.

    The companions in `values` are written but not logged, like
    home_market_value_source in copy_to.
    """
    return write_groups(financial_status, [(values, note)])


def write_groups(financial_status, groups):
    """write() for several (values, note) groups, in ONE save.

    Every save of a financial_status row recalculates that client's cached
    savings (signals.financial_status_refresh_cached_savings) -- seconds each
    from outside AWS -- so align_household saves each row once, not once per
    kind of change.
    """
    if financial_status is None:
        return []
    logged = set(SHARED_FIELDS) - _UNLOGGED
    written, edits = [], []
    for values, note in groups:
        for column, value in (values or {}).items():
            if getattr(financial_status, column) == value:
                continue
            if column in logged:
                edits.append(
                    {
                        "field_key": column,
                        "old": getattr(financial_status, column),
                        "new": value,
                        "note": note,
                        "financial_status_id": financial_status.pk,
                    }
                )
            setattr(financial_status, column, value)
            if column not in written:
                written.append(column)
    if written:
        financial_status.save(update_fields=written)
    return edits


def rows_for(user):
    """Every financial_status row a page reads this client's house from.

    Pages render the NEWEST row (latest_financial_status); the soft pull page
    writes to the LOWEST-id row. For the 3,271 clients with more than one row
    those differ, and a copy to only one of them is invisible on the other's
    pages. Both, then, without repeating a client with one row.
    """
    from sales_app.completeness.selection import latest_financial_status
    from sales_app.models import FinancialStatus

    rows = []
    for row in (
        latest_financial_status(user),
        FinancialStatus.objects.filter(user_id=user.user_id)
        .order_by("financial_status_id")
        .first(),
    ):
        if row is not None and all(row.pk != seen.pk for seen in rows):
            rows.append(row)
    return rows


def record(user_id, edits, *, edited_by, screen):
    """ClientFieldEdit rows for `edits`, as the soft pull save writes them."""
    from django.utils import timezone

    from sales_app import summary_panel
    from sales_app.models import ClientFieldEdit

    if not edits:
        return
    now = timezone.now()
    ClientFieldEdit.objects.bulk_create(
        ClientFieldEdit(
            user_id=user_id,
            financial_status_id=edit.get("financial_status_id"),
            field_key=edit["field_key"],
            old_value=summary_panel.audit_text(edit["field_key"], edit["old"]),
            new_value=summary_panel.audit_text(edit["field_key"], edit["new"]),
            note=edit.get("note", ""),
            screen=screen,
            edited_by=edited_by,
            edited_at=now,
        )
        for edit in edits
    )


# Home values further apart than this are not settled automatically; a rep
# decides on the household view, which shows both. Salvador, 2026-10-22, on the
# prod dry run: 95% of linked pairs' home values are within 15% of each other,
# and for the other 844 the kept figure would be the primary's by default --
# effectively a coin flip.
HOME_VALUE_SETTLE_MAX_GAP = Decimal("0.15")


def home_value_gap(a, b):
    """|a - b| as a fraction of the larger of the two."""
    larger = max(abs(Decimal(a)), abs(Decimal(b)))
    return abs(Decimal(a) - Decimal(b)) / larger if larger else Decimal("0")


def _winner(first_row, second_row, column):
    """Which file's figure the household keeps where the two disagree.

    Salvador, 2026-10-22: a home value a rep typed wins; otherwise the file
    whose data is newer (data_as_of) wins; on a tie, or with neither dated,
    the primary's (`first`, the lower user_id -- the same order roles use).
    Returns ("first" | "second", reason), reason one of "typed", "newer",
    "primary".
    """
    from sales_app.services import MANUAL_SOURCE

    if column == "home_market_value":
        typed = [
            getattr(row, "home_market_value_source", None) == MANUAL_SOURCE
            for row in (first_row, second_row)
        ]
        if typed[0] != typed[1]:
            return ("first" if typed[0] else "second"), "typed"
    first_as_of = getattr(first_row, "data_as_of", None)
    second_as_of = getattr(second_row, "data_as_of", None)
    if second_as_of is not None and (first_as_of is None or second_as_of > first_as_of):
        return "second", "newer"
    if first_as_of is not None and (second_as_of is None or first_as_of > second_as_of):
        return "first", "newer"
    return "first", "primary"


def align_household(first, second, *, edited_by, screen, apply=True):
    """Put a linked pair's two files on one set of house figures.

    Run when two files are linked, and by the align_household_property
    backfill for households linked before linking did it. `first` is the
    primary (lower user_id).

    - A figure only one file holds is copied to the other (a blank filled).
    - Where both hold a figure and they differ, the household keeps one --
      see _winner -- and the other file is overwritten, logged with its old
      value on that file. Except home values more than
      HOME_VALUE_SETTLE_MAX_GAP apart, which are left for a rep.

    Each member's figures come from the other's display row and are written
    to every row of the member's that a page reads (rows_for). Balances and
    payments are never touched: they are not in SHARED_FIELDS.

    With apply=False nothing is written; the return value says what would be.
    Returns {"filled": {user_id: [column]}, "settled": {user_id: [column]},
    "disagree": [column]}.
    """
    from sales_app.completeness.selection import latest_financial_status

    users = {"first": first, "second": second}
    display = {key: latest_financial_status(user) for key, user in users.items()}
    disagree = disagreements(display["first"], display["second"])
    home_values = (
        (display["first"].home_market_value, display["second"].home_market_value)
        if "home_market_value" in disagree
        else None
    )
    # Left for a rep: home values too far apart to pick one automatically.
    unsettled = []
    if home_values and home_value_gap(*home_values) > HOME_VALUE_SETTLE_MAX_GAP:
        unsettled.append("home_market_value")
    decided = {
        column: _winner(display["first"], display["second"], column)
        for column in disagree
        if column not in unsettled
    }
    result = {
        "filled": {},
        "settled": {},
        "disagree": disagree,
        # {column: reason} -- what picked the household's figure.
        "decided_by": {column: reason for column, (_side, reason) in decided.items()},
        # Both files' home values, when they disagree, for the dry run's gaps.
        "home_values": home_values,
        # Disagreements deliberately left for a rep.
        "unsettled": unsettled,
        # {user_id: [column]} -- dates rewritten in the form the app reads.
        "tidied": {},
        # The financial_status rows actually saved (apply only).
        "written_rows": [],
    }

    for target, source in (("first", "second"), ("second", "first")):
        source_row = display[source]
        fills = blanks_to_fill(display[target], source_row)
        settles = {}
        for column in decided:
            if decided[column][0] == source:
                settles[column] = _value(source_row, column)
                for companion in _COMPANIONS.get(column, ()):
                    settles[companion] = getattr(source_row, companion, None)
        if fills:
            result["filled"][users[target].user_id] = [
                c for c in fills if c not in _COMPANION_COLUMNS
            ]
        if settles:
            result["settled"][users[target].user_id] = [
                c for c in settles if c not in _COMPANION_COLUMNS
            ]
        tidy = {
            column: value
            for column, value in unreadable_dates(display[target]).items()
            if column not in settles
        }
        if tidy:
            result["tidied"][users[target].user_id] = list(tidy)
        if not apply or not (fills or settles or tidy):
            continue
        source_id = users[source].user_id
        fill_note = f"Filled from household member {source_id}, whose file had it."
        settle_note = (
            f"Matched to household member {source_id}'s figure "
            "(the household keeps a rep-typed home value, else the newer data)."
        )
        for row in rows_for(users[target]):
            # Blanks are re-checked per row: a second row may already hold a
            # figure the display row lacks. A companion travels only with its
            # own column.
            row_fills = {}
            for column, value in fills.items():
                if column in _COMPANION_COLUMNS or not _blank(
                    getattr(row, column, None)
                ):
                    continue
                row_fills[column] = value
                for companion in _COMPANIONS.get(column, ()):
                    row_fills[companion] = fills[companion]
            # Each row's own unreadable dates, not only the display row's.
            row_tidy = {
                column: value
                for column, value in unreadable_dates(row).items()
                if column not in settles and column not in row_fills
            }
            edits = write_groups(
                row,
                [
                    (row_tidy, TIDY_NOTE),
                    (row_fills, fill_note),
                    (settles, settle_note),
                ],
            )
            if edits or row_tidy or row_fills or settles:
                result["written_rows"].append(row)
            record(users[target].user_id, edits, edited_by=edited_by, screen=screen)
    return result


_COMPANION_COLUMNS = {c for companions in _COMPANIONS.values() for c in companions}
TIDY_NOTE = "Same date, rewritten in the form the app reads (was stored as a decimal)."


def labels_for(changes):
    """Rep-readable names for a set of changed columns, for a save message."""
    names = {
        "home_market_value": "home value",
        "purchase_price": "purchase price",
        "purchase_date": "purchase date",
        "property_taxes": "property taxes",
        "homeowners_insurance_annual": "insurance",
        "property_tax_exempt": "tax exemption",
        "insurance_escrowed": "insurance escrow",
        "lender": "lender",
        "original_loan_amount": "original loan amount",
        "original_loan_date": "original loan date",
        "va_loan_date": "VA loan date",
        "mortgage_current_rate": "mortgage rate",
        "mortgage_term_length": "mortgage term",
        "second_mortgage_current_rate": "2nd mortgage rate",
        "second_mortgage_term_length": "2nd mortgage term",
    }
    return [
        names[column]
        for column in SHARED_FIELDS
        if column in changes and column in names
    ]


# ---------------------------------------------------------------------------
# The household view's Home & mortgage card
# ---------------------------------------------------------------------------


def _clean_money(field, raw):
    try:
        value = Decimal(raw.replace(",", "").replace("$", ""))
    except InvalidOperation:
        raise PropertyEditError(field, f"{EDITABLE[field].label} must be a number.")
    if value < 0:
        raise PropertyEditError(field, f"{EDITABLE[field].label} cannot be negative.")
    if field == "home_market_value" and value == 0:
        raise PropertyEditError(field, "Home value must be more than zero.")
    return value.quantize(Decimal("0.01"))


def _clean_rate(field, raw):
    try:
        value = Decimal(raw.replace("%", ""))
    except InvalidOperation:
        raise PropertyEditError(field, f"{EDITABLE[field].label} must be a number.")
    # Same bounds and wording as the Edit page (mortgage_rate_error).
    if not RATE_MIN <= value <= RATE_MAX:
        raise PropertyEditError(
            field,
            f"{EDITABLE[field].label} must be between {RATE_MIN}% and {RATE_MAX}%. "
            "Enter it as a percent, so 5.75 for 5.75%.",
        )
    return value.quantize(Decimal("0.01"))


def _clean_term(field, raw):
    if not raw.isdigit() or not 1 <= int(raw) <= 480:
        raise PropertyEditError(
            field,
            f"{EDITABLE[field].label} must be a whole number of months, 1 to 480.",
        )
    return int(raw)


_CLEANERS = {"money": _clean_money, "rate": _clean_rate, "term": _clean_term}


def clean_edits(payload):
    """{column: value} from the card's {column: text}. Blank clears to NULL.

    Raises PropertyEditError for the first value that cannot be stored, and
    for any key the card does not edit -- a page must not be able to write a
    column through here just by naming it.
    """
    cleaned = {}
    for field, raw in (payload or {}).items():
        spec = EDITABLE.get(field)
        if spec is None:
            raise PropertyEditError(field, "That field cannot be edited here.")
        text = str(raw if raw is not None else "").strip()
        if text == "":
            if field == "home_market_value":
                raise PropertyEditError(
                    field,
                    "Home value cannot be blank. Edit the client file to clear it.",
                )
            cleaned[field] = None
            continue
        cleaned[field] = _CLEANERS[spec.kind](field, text)
    return cleaned


def _text(field, value):
    if value is None:
        return ""
    if EDITABLE[field].kind == "term":
        return str(int(value))
    value = Decimal(value)
    if EDITABLE[field].kind == "money" and value == value.to_integral_value():
        return str(int(value))
    return f"{value:f}"


def _display(field, value):
    if value is None:
        return "Unknown"
    kind = EDITABLE[field].kind
    if kind == "money":
        return f"${Decimal(value):,.0f}"
    if kind == "rate":
        return f"{Decimal(value):.2f}%"
    return f"{int(value)} months"


def card_values(rows, names):
    """What each line of the Home & mortgage card shows and starts from.

    `rows` is each member's financial_status (None for a member with none),
    `names` their first names, in the same order. Where the two files
    disagree the line says so, naming whose figure is whose, and the input
    starts from the first member's value; saving it puts both files on the
    figure kept.

    Returns the {"inputs", "displays"} shape partials/_summary_panel_js.html
    reads after a save, plus "differs": the lines whose files disagree.
    """
    inputs, displays, differs = {}, {}, []
    for field in EDITABLE:
        values = [
            getattr(row, field, None) if row is not None else None for row in rows
        ]
        first = values[0] if values else None
        inputs[field] = _text(field, first)
        if len(set(values)) > 1:
            differs.append(field)
            displays[field] = " / ".join(
                f"{_display(field, value)} ({name})"
                for value, name in zip(values, names)
            )
        else:
            displays[field] = _display(field, first)
    return {"inputs": inputs, "displays": displays, "differs": differs}
