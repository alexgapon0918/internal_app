import math
from datetime import datetime
from django import template

from sales_app.client_types import (
    LEVEL_TO_DISPLAY,
    LEVEL_TO_TYPE_FIELD,
    PORTAL_TYPE_CHOICES,
    is_dscr_level,
    offers_va_only_materials,
)
from sales_app import figures
from sales_app.date_formats import parse_purchase_date
from sales_app.utils.zip_code import format_zip_code
from sales_app.utils.person_name import display_name

# Aliased: this module registers filters of the same names, and a bare
# `from ... import field_label` would have the filter shadow the function it
# is supposed to call.
from sales_app.property_timeline import display as display_module

register = template.Library()


# The display layer's rounding rules (sales_app/figures.py) for figures that
# are not in calculated_data.display: DSCR, household and bureau rows, vendor
# data. One rule each, in one place; templates never floatformat or do math.


@register.filter
def whole(value):
    """Whole dollars (or a whole count), half up: 1946.5 -> 1947. Blank -> ""."""
    rounded = figures.money(value)
    return "" if rounded is None else rounded


@register.filter
def rate3(value):
    """A rate already in percent, to 3 decimals: 7.78 -> 7.780. Blank -> ""."""
    rounded = figures.rate_from_percent(value)
    return "" if rounded is None else rounded


@register.filter
def pct(value):
    """A percent that is not a rate (a share, DTI), whole. Blank -> ""."""
    rounded = figures.percent(value)
    return "" if rounded is None else rounded


@register.filter
def payments_left(entry):
    """A soft-pull row's balance over its payment: whole months, or "-"."""
    balance = getattr(entry, "balance_amount", None)
    payment = getattr(entry, "payment_amount", None)
    if not balance or not payment or payment <= 0:
        return "-"
    return figures.whole(figures._decimal(balance) / figures._decimal(payment))


@register.filter
def years_whole(months):
    """A term in months as whole years, half up. Blank -> ""."""
    rounded = figures.years(months)
    return "" if rounded is None else rounded


@register.inclusion_tag("partials/portal_client_type_options.html")
def render_portal_client_type_options(selected_type=""):
    """Render portal type <option> list from PORTAL_TYPE_CHOICES (EXSTNGIMPL-191)."""
    return {
        "portal_type_choices": PORTAL_TYPE_CHOICES,
        "selected_type": selected_type or "",
    }


REPORT_SECTION_LABELS = {
    "late_pays": "late payments",
    "collections": "collections and charge-offs",
    "credit_factors": "credit factors",
    "summary": "the report summary",
}


@register.filter
def report_section_names(value):
    """SoftPullCreditSummary.parse_failed_sections -> sales-floor English.

    Stored comma-joined ("late_pays,collections"). A rep reads the rendered
    line mid-call, and `late_pays` is a database value, not English.

    An unrecognised key falls through to ITSELF rather than being dropped. A
    section we cannot NAME is still a section we could not READ, and silently
    dropping it would restore the exact false-clean reading the warning that
    carries this exists to prevent.

    Joined with plain commas, not "a, b and c": two of the labels already
    contain "and" ("collections and charge-offs"), so a trailing conjunction
    would read as one compound section rather than two.
    """
    if not value:
        return ""
    parts = [part.strip() for part in str(value).split(",")]
    return ", ".join(REPORT_SECTION_LABELS.get(part, part) for part in parts if part)


@register.filter
def level_to_display(level):
    """Map FinancialStatus.level to display label (e.g. 6 → Conventional)."""
    try:
        return LEVEL_TO_DISPLAY.get(int(level), "")
    except (TypeError, ValueError):
        return ""


@register.filter
def level_to_portal_type(level):
    """Map FinancialStatus.level to portal type selector value (e.g. 5 → DSCR)."""
    try:
        return LEVEL_TO_TYPE_FIELD.get(int(level), "")
    except (TypeError, ValueError):
        return ""


@register.filter
def format_purchase_date(value):
    parsed = parse_purchase_date(value)
    if parsed is None:
        return value
    return parsed.strftime("%B %-d, %Y")  # For Linux/Mac


@register.filter
def purchase_year(value):
    """The purchase year, or "" -- never the tail of a YYYYMMDD ("0427")."""
    parsed = parse_purchase_date(value)
    return parsed.year if parsed else ""


@register.filter
def format_date_mmddyyyy(value):
    if not value:
        return value

    value = str(value).strip()

    date_formats = [
        "%Y-%m-%dT%H:%M:%S.%fZ",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S UTC",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
    ]

    for fmt in date_formats:
        try:
            dt = datetime.strptime(value, fmt)
            return dt.strftime("%m/%d/%Y")
        except (ValueError, TypeError):
            continue

    return value


@register.filter
def max(value, arg):
    try:
        return float(value) if float(value) > float(arg) else float(arg)
    except (ValueError, TypeError):
        return ""


@register.filter
def add_numbers(value, arg):
    try:
        return float(value) + float(arg)
    except (ValueError, TypeError):
        return 0


@register.filter
def as_percent(value, digits=0):
    """A fraction as a percentage, or an em dash. None must never render 0%.

    Elementix ratios (LTV, gross yield, private-money share) are stored as
    fractions all the way through the view, specifically so a second
    consumer of the same normalized rows never sees a value that means one
    thing before a template renders it and another after. This filter is the
    one place the fraction-to-percent conversion happens, and the one place
    "we don't know" (None) is told apart from "zero percent" (a real 0.0).
    """
    if value is None:
        return "—"
    try:
        return f"{float(value) * 100:.{int(digits)}f}%"
    except (TypeError, ValueError):
        return "—"


# Legal-form abbreviations that must stay upper case. Django's |title would
# render county vesting "BENNETT PROPERTY GROUP LLC" as "... Llc".
# Only forms that are ALWAYS written upper case. Inc., Co., Corp. and Ltd. are
# conventionally mixed case, so |title already renders them correctly and
# listing them here would make them wrong.
_ENTITY_SUFFIXES = frozenset(
    {
        "LLC",
        "L.L.C.",
        "PLLC",
        "LLP",
        "LP",
        "PC",
        "PA",
        "REIT",
        "II",
        "III",
        "IV",
    }
)


@register.filter
def entity_name(value):
    """Title-case a company or vesting name, keeping LLC / INC / LP upper.

    The DSCR book prints a holding entity on its cover (EXSTNGIMPL-288) and the
    source is PropertyEntry.owner_names -- county recording data, which arrives
    upper case. |title alone turns "LLC" into "Llc" on a client-facing cover.

    Only the abbreviation list is special-cased; nothing else is inferred about
    the name, and an empty value stays empty so the caller's {% if %} still
    suppresses the line.
    """
    if not value:
        return ""
    words = []
    for word in str(value).split():
        words.append(word.upper() if word.upper() in _ENTITY_SUFFIXES else word.title())
    return " ".join(words)


@register.filter
def address_line(value, index=1):
    """One line of a vendor address: 1 = street, 2 = city/state/ZIP.

    PropertyEntry.address is stored exactly as Pre-Fi sent it, embedded newline
    and all ("14 Union St\nSan Diego, CA 92101") -- see the model docstring for
    why it is not normalised. The DSCR snapshot page prints the street bold and
    the city underneath it, so it needs the halves separately.

    A single-line address returns itself as line 1 and "" as line 2, so the
    second element never renders the whole address a second time.
    """
    if not value:
        return ""
    lines = [line.strip() for line in str(value).splitlines() if line.strip()]
    try:
        index = int(index)
    except (TypeError, ValueError):
        return ""
    if index < 1 or index > len(lines):
        return ""
    # Everything after the street belongs on the second line -- an address that
    # arrives in three parts must not lose its ZIP.
    if index == 2:
        return ", ".join(lines[1:])
    return lines[index - 1]


@register.filter
def compact_money(value):
    """A dollar figure as $1,234 / $45K / $2.4M, or an em dash for None.

    The DSCR book quotes portfolio-scale figures next to monthly ones on the
    same page (EXSTNGIMPL-288), so the K/M shortening the short book writes
    inline as a three-branch {% if %} is needed five times over. One filter
    instead, so the thresholds cannot drift between rows.

    None renders an em dash, never $0: on a portfolio page 0 is a fact about
    the client and None is a property whose value the county did not give us.
    Same rule as as_percent above.
    """
    # The display layer's compact rule (figures.compact), so the DSCR book and
    # the books print $45K / $1.04M the same way.
    text = figures.compact(value)
    return "\u2014" if text is None else text


@register.filter
def format_phone(value):
    """
    Removes +1 country code and formats as XXX-XXX-XXXX
    """
    if not value:
        return value

    phone_str = str(value).strip()
    digits = "".join(filter(str.isdigit, phone_str))

    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]

    if len(digits) == 10:
        return f"{digits[0:3]}-{digits[3:6]}-{digits[6:10]}"

    return value


@register.filter
def format_zip(value):
    """Zero-pad truncated ZIPs for display (EXSTNGIMPL-323)."""
    return format_zip_code(value)


@register.filter
def person_tab_title(person):
    """Browser tab label: display_name with a \"User <id>\" empty fallback.

    Pair with |default:\"User Details\" when person is missing entirely.
    """
    if person is None:
        return ""
    if isinstance(person, dict):
        user_id = person.get("user_id")
    else:
        user_id = getattr(person, "user_id", None)
    fallback = f"User {user_id}" if user_id is not None else ""
    return display_name(person, fallback=fallback)


@register.filter
def dscr_level(level):
    """Whether this client gets the DSCR book in place of the two general ones.

    jane on EXSTNGIMPL-288: "let's strip the long book from DSCR clients, only
    leave updated DSCR book available". Same thin-wrapper reasoning as
    va_only_materials below -- the rule lives in client_types, and the template
    asks a named question rather than testing client_level == 5 inline.
    """
    return is_dscr_level(level)


@register.filter
def va_only_materials(level):
    """Whether the rep's menu offers the five envelopes and the one-pagers.

    Thin wrapper so the rule lives in client_types with its reasoning, and the
    template asks a named question instead of testing `client_level == 1 or
    client_level == 2` inline at six separate items. Scattered raw level tests
    are the root cause EXSTNGIMPL-337 is about; a gate is not the place to add
    more.
    """
    return offers_va_only_materials(level)


@register.filter
def softpull_origin(entry):
    """ "verified", "manual" or "unknown" for a soft-pull row (EXSTNGIMPL-341).

    Thin wrapper so the rule lives in softpull_origin.py with its reasoning and
    its production counts, and the template asks a named question rather than
    testing entry.client_token and entry.source inline at fourteen rows.
    """
    from sales_app.softpull_origin import entry_origin

    return entry_origin(entry)


@register.filter
def softpull_origin_label(entry):
    """The word a rep reads, or "" when there is nothing honest to say."""
    from sales_app.softpull_origin import entry_origin_label

    return entry_origin_label(entry)


@register.filter
def benefit_state(value):
    """Three-way state for a headline savings figure (EXSTNGIMPL-325 4b).

    Returns "positive", "none" or "unknown".

    The benefit cards used to ask one question — is the figure None? — and so
    had two states, a number and an em dash. That prints "-$7.59" and
    "-0.67 Years" as achievements whenever the quoted terms are worse than the
    terms the client already has, which reps then raise as calculation bugs.
    The arithmetic is right; presenting a loss as a saving is the bug.

    Three states because "we have no figure" and "the figure is not a benefit"
    are different answers and deserve different words. An em dash for the
    first (unchanged), "No benefit at current rates" for the second.

    Zero counts as "none". A $0.00 payment reduction is not a saving to lead
    with, and the alternative — printing it as a benefit — is the same
    overstatement in a smaller font.

    Anything unparseable is "unknown", not "none": a value we cannot read is
    a value we cannot call negative. That also keeps the em dash as the
    honest fallback, rather than telling a rep there is no benefit because a
    string arrived where a number was expected.
    """
    if value is None or value == "":
        return "unknown"
    try:
        return "positive" if float(value) > 0 else "none"
    except (TypeError, ValueError):
        return "unknown"


@register.filter
def late_pay_events(item):
    """A late-pay item's events for the row's chips (EXSTNGIMPL-382).

    See sales_app.utils.prefi.adverse.late_events_for_display.
    """
    from sales_app.utils.prefi.adverse import late_events_for_display

    return late_events_for_display(
        getattr(item, "detail", ""), getattr(item, "history_shape", "")
    )


@register.filter
def late_band(days):
    """Severity band for a late-pay chip: 30, 60, or 90 (90 and worse)."""
    try:
        days = int(days)
    except (TypeError, ValueError):
        return "30"
    if days >= 90:
        return "90"
    return "60" if days >= 60 else "30"


@register.filter
def effective_benefit(calculated, override):
    """The figure a benefit card shows: the rep's override, if one is set.

    EXSTNGIMPL-382. `override` is a SoftPullBenefitOverride, or "" when the
    template looked one up and there was none.
    """
    return override.value if override else calculated


# ---------------------------------------------------------------------------
# Property timeline (EXSTNGIMPL-47). Thin wrappers only -- every rule lives in
# sales_app.property_timeline.display, which is pure and testable without a
# template engine.
# ---------------------------------------------------------------------------


@register.filter
def field_label(field):
    """`original_loan_date` -> `Original loan date`."""
    return display_module.field_label(field)


@register.filter
def kind_label(kind):
    """`purchase_loan` -> `Purchase loan`."""
    return display_module.kind_label(kind)


@register.filter
def finding_value(value, field):
    """One deed-vs-bureau cell, printed to suit the field it came from."""
    return display_module.finding_value(value, field)


@register.filter
def pretty_date(value):
    """Any date the payload carries -> `3 Oct 2003`, or the raw text."""
    return display_module.pretty_date(value)


@register.filter
def money(value):
    """`409700.0` -> `$409,700`."""
    return display_module.money(value)


@register.filter
def signed_money(value):
    """A change: `2090` -> `+$2,090`, `-713` -> `-$713`, `0` -> `$0`."""
    text = display_module.money(value)
    if text.startswith("$") and text != "$0":
        return "+" + text
    return text


@register.filter
def months_as_years(value):
    """A term in months -> years to one decimal, or an em dash (EXSTNGIMPL-391).

    `138` -> `11.5`. Used for the GoodLoan "Years of repayment" cell, which
    printed a hard-coded 11.5 for every client. A term we do not have (None,
    blank, unparseable) or that the amortisation could not produce (0, or the
    -1 sentinel calculate_total_interest_and_months_with_extra_payments returns
    on bad input) is not a number of years, so it renders as "—" rather than a
    figure a client could read as real.
    """
    try:
        months = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(months) or months <= 0:  # NaN/inf, zero, -1 sentinel
        return "—"
    return f"{months / 12:.1f}"


@register.inclusion_tag("partials/_see_the_math.html", takes_context=True)
def see_the_math(context, key, result=None, scope=None):
    """The Dev group's "See the math" toggle beside one figure (show_the_math.py).

    Renders nothing unless the client page set ``show_math`` (a Dev user, see
    show_the_math.allowed), or when no formula is recorded for ``key``.
    """
    from sales_app import show_the_math

    if not context.get("show_math"):
        return {}
    return {
        "math": show_the_math.explain(
            key, context.get("calculated_data"), result, scope
        )
    }
