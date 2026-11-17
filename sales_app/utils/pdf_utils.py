import re
import io
import zipfile
import tempfile
import subprocess
import os
import math
import unicodedata
from weasyprint import HTML
from django.http import HttpResponse

from .. import figures
from ..date_formats import age_from_birth_month as calculate_age_from_birth_date
from ..benefit_narrative import show_effective_rate_benefit_from_totals
from .pdf_box_fixer import fix_pdf_page_boxes
from .zip_code import format_zip_code

# EXSTNGIMPL-274: suffixes for downloadable PDF filenames
PDF_FILENAME_SUFFIX_BOOK = "SP"
PDF_FILENAME_SUFFIX_SHORT_BOOK = "SSP"
# EXSTNGIMPL-288. DSCR clients get one book, not a long/short pair, so this
# suffix has no sibling.
PDF_FILENAME_SUFFIX_DSCR_BOOK = "DSCR"
PDF_FILENAME_SUFFIX_PREVIEW = "preview"

_STREET_TYPE_RE = re.compile(
    r"\b(?:"
    r"streets?|st|roads?|rd|avenues?|ave|boulevards?|blvd|"
    r"drives?|dr|lanes?|ln|courts?|ct|circles?|cir|ways?|"
    r"places?|pl|terraces?|ter|highways?|hwy|parkways?|pkwy|"
    r"trails?|trl"
    r")\b\.?$",
    re.IGNORECASE,
)
_UNIT_RE = re.compile(
    r"(?:,?\s*)\b(?:apt|apartment|unit|suite|ste|bldg|building)\b\.?\s*[\w-]*",
    re.IGNORECASE,
)
_HASH_UNIT_RE = re.compile(r"#\s*[\w-]+")
_LEADING_STREET_NUM_RE = re.compile(r"^(\d+[A-Za-z]?)\s+(.*)$")


def sanitize_filename(val):
    """Sanitize a value for use in filenames. Replaces '/' with '_' to avoid S3 creating subfolders."""
    if not val:
        return ""
    return str(val).strip().lower().replace(" ", "_").replace("/", "_")


def slugify_filename_component(val):
    """Lowercase ASCII slug for one filename segment (names, street parts)."""
    if not val:
        return ""
    text = unicodedata.normalize("NFKD", str(val))
    text = text.encode("ascii", "ignore").decode("ascii")
    text = text.strip().lower()
    text = re.sub(r"[\s/]+", "_", text)
    text = re.sub(r"[^a-z0-9_]+", "", text)
    text = re.sub(r"_+", "_", text).strip("_")
    return text


def parse_street_address(address):
    """
    Return (street_number, street_name) for PDF filenames.
    Drops unit/apt markers and common street-type suffixes.
    """
    if not address:
        return "", ""

    text = str(address).strip()
    text = _UNIT_RE.sub(" ", text)
    text = _HASH_UNIT_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = _STREET_TYPE_RE.sub("", text).strip(" ,.")
    text = re.sub(r"\s+", " ", text).strip()

    match = _LEADING_STREET_NUM_RE.match(text)
    if match:
        return (
            slugify_filename_component(match.group(1)),
            slugify_filename_component(match.group(2)),
        )
    return "", slugify_filename_component(text)


def generate_download_pdf_filename(user, document_suffix):
    """
    {first}_{last}_{streetnum}_{streetname}_{suffix}.pdf

    document_suffix: SP (book), SSP (short book), DSCR (DSCR book), or preview.
    """
    raw_suffix = str(document_suffix or "").strip()
    if raw_suffix.lower().endswith(".pdf"):
        raw_suffix = raw_suffix[:-4]
    if raw_suffix.upper() in (
        PDF_FILENAME_SUFFIX_BOOK,
        PDF_FILENAME_SUFFIX_SHORT_BOOK,
        PDF_FILENAME_SUFFIX_DSCR_BOOK,
    ):
        suffix = raw_suffix.upper()
    else:
        suffix = slugify_filename_component(raw_suffix) or PDF_FILENAME_SUFFIX_PREVIEW

    parts = [
        slugify_filename_component(getattr(user, "first_name", None)),
        slugify_filename_component(getattr(user, "last_name", None)),
    ]
    street_number, street_name = parse_street_address(getattr(user, "address", None))
    if street_number:
        parts.append(street_number)
    if street_name:
        parts.append(street_name)
    parts.append(suffix)

    base = "_".join(part for part in parts if part)
    base = re.sub(r"_+", "_", base).strip("_")
    if not base:
        base = suffix
    if base.lower().endswith(".pdf"):
        return base
    return f"{base}.pdf"


def outline_pdf_bytes(pdf_bytes):
    """Outline fonts in PDF using Ghostscript."""
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as temp_pdf:
        temp_pdf.write(pdf_bytes)
        temp_pdf_path = temp_pdf.name

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as outlined_pdf:
        outlined_pdf_path = outlined_pdf.name

    try:
        subprocess.run(
            [
                "gs",
                "-sDEVICE=pdfwrite",
                "-dCompatibilityLevel=1.4",
                "-dPDFSETTINGS=/printer",
                "-dNOPAUSE",
                "-dQUIET",
                "-dBATCH",
                f"-sOutputFile={outlined_pdf_path}",
                temp_pdf_path,
            ],
            check=True,
            capture_output=True,
        )

        with open(outlined_pdf_path, "rb") as f:
            return f.read()
    except (subprocess.CalledProcessError, FileNotFoundError):
        # If Ghostscript fails or is not available, return original PDF
        return pdf_bytes
    finally:
        # Clean up temporary files
        for path in [temp_pdf_path, outlined_pdf_path]:
            try:
                os.unlink(path)
            except OSError:
                pass


def fix_pdf_boxes(pdf_bytes):
    """
    Fix PDF page boxes (TrimBox, BleedBox, MediaBox) based on crop marks.

    Args:
        pdf_bytes: PDF file as bytes

    Returns:
        Fixed PDF as bytes
    """
    try:
        return fix_pdf_page_boxes(pdf_bytes)
    except Exception as e:
        import logging

        logger = logging.getLogger(__name__)
        logger.warning(
            f"Failed to fix PDF page boxes: {str(e)}. Returning original PDF."
        )
        return pdf_bytes


def generate_pdf_from_html(html_string, css_files, request, section_class=None):
    """
    Generate PDF from HTML string with specified CSS and JavaScript files.

    Args:
        html_string: The HTML content
        css_files: List of CSS file paths (relative to static)
        request: Django request object for building absolute URLs
        section_class: Optional CSS class to extract from HTML
        js_files: Optional list of JavaScript file paths (relative to static)

    Returns:
        PDF bytes
    """
    # Extract section if specified
    if section_class:
        match = re.search(
            f'<section class="{section_class}"[\\s\\S]*?</section>', html_string
        )
        if match:
            section_html = match.group(0)
            inner_content = re.sub(
                f'^<section class="{section_class}"[^>]*>|</section>$',
                "",
                section_html,
                flags=re.DOTALL,
            )
        else:
            inner_content = html_string  # fallback
    else:
        inner_content = html_string

    # Build CSS links
    css_links = []
    for css_file in css_files:
        css_url = request.build_absolute_uri(f"/static/css/{css_file}")
        css_links.append(f'<link rel="stylesheet" href="{css_url}">')
        import logging

        logging.getLogger(__name__).info("css_links: %s", css_url)

    # Create minimal HTML
    minimal_html = f"""
    <html>
    <head>
        <meta charset='utf-8'>
        {''.join(css_links)}
    </head>
    <body>
        {inner_content}
    </body>
    </html>
    """

    return HTML(
        string=minimal_html, base_url=request.build_absolute_uri("/")
    ).write_pdf()


def create_zip_response(files_data, zip_filename):
    """
    Create a ZIP file response from a list of file data.

    Args:
        files_data: List of dicts with 'filename' and 'content' keys
        zip_filename: Name for the ZIP file

    Returns:
        HttpResponse with ZIP file
    """
    zip_buffer = io.BytesIO()

    with zipfile.ZipFile(zip_buffer, "w") as zip_file:
        for file_data in files_data:
            filename = file_data["filename"]
            content = file_data["content"]
            zip_file.writestr(filename, content)

    zip_buffer.seek(0)

    response = HttpResponse(zip_buffer, content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="{zip_filename}"'
    return response


def generate_user_filename(user, prefix, suffix=".pdf"):
    """
    Generate a standardized filename for a user.

    Args:
        user: User object
        prefix: Filename prefix
        suffix: File extension

    Returns:
        Sanitized filename string
    """
    first_name = sanitize_filename(user.first_name)
    last_name = sanitize_filename(user.last_name)
    address = sanitize_filename(user.address)
    city = sanitize_filename(user.city)
    zip_code = sanitize_filename(format_zip_code(user.zip_code))

    return f"{prefix}_{first_name}_{last_name}_{address}_{city}_{zip_code}{suffix}"


def irrrl_schedule(today):
    """The months an IRRRL letter names, from the date it is generated.

    EXSTNGIMPL-290 review. This was today + 2, which put the whole timeline a
    month in the past: a letter dated 16 October 2026 showed closing in
    September and a "skipped" October payment that was already due.

    The real sequence is that the client closes EARLY in a month, skips the
    payment due that same month -- closing before the 15th rolls it into the
    payoff -- and the one after, so the first new payment lands two months
    after closing. Closing next month therefore puts the first payment three
    months out.

    Returns payment_month (the first new payment), skipped_payment_months (the
    two deferred, as a sentence) and irrrl_timeline_months (the four dots:
    closing, the two deferred, the first new payment). One derivation, so page
    3's timeline and page 4's sentence cannot disagree about the calendar.

    Closing shares its month with the first deferred payment, which is why the
    first dot is "Early <month>" -- the two dots are one month, and "early" is
    the condition the deferral depends on.
    """
    from dateutil.relativedelta import relativedelta

    payment_month_date = (today + relativedelta(months=3)).replace(day=1)
    payment_month = payment_month_date.strftime("%B")
    skipped = [
        (payment_month_date - relativedelta(months=offset)).strftime("%B")
        for offset in (2, 1)
    ]
    return {
        "payment_month": payment_month,
        "skipped_payment_months": " and ".join(skipped),
        "irrrl_timeline_months": [
            f"Early {skipped[0]}",
            skipped[0],
            skipped[1],
            payment_month,
        ],
    }


def _letter_pain_point_impact(user_id):
    """Pain Point Impact 1..n for the letter, or [] when it cannot be read.

    Thin wrapper over views._pain_point_impact, which already degrades to []
    when painpoint_profiles is missing -- that table is hand-applied on
    production like property_tax_readings was, and a letter must not 500
    because a rank is unavailable. Imported inside the function: views
    imports this module, so a module-level import would be circular.
    """
    try:
        from sales_app.views import _pain_point_impact

        return _pain_point_impact(user_id)
    except Exception:  # pragma: no cover - defensive, same reason as above
        import logging

        logging.getLogger(__name__).warning(
            "letter variant: pain point impact unavailable", exc_info=True
        )
        return []


def letter_variant_for(surface, level, user_id, context):
    """The page-3 headline slug for this client, or None for no variant.

    EXSTNGIMPL-401. Letters only: the books and rebuttals have their own copy,
    and this costs a query.

    LEVEL 1 ONLY, and the gate has to be here rather than in the template.
    second_letter.html routes IRRRL and DSCR to their own pages, so its `else`
    branch looks like "VA" -- it is not. FHA, HELOC, Conventional, Purchase,
    the general cash-out and every client carrying no level at all land there
    too. Gating on the template's shape instead of the level shipped these
    headlines to all of them (Salvador, review of #604). jane on 290 was
    explicit: "Variables stay only for VA for now."

    None means the template falls through to the headline the client had
    before this ticket -- not a blank, and not someone else's pain point.

    Its own function so the rule can be tested without a full financial
    fixture for every level; the first version of this test mirrored the
    condition instead of calling it, and would have passed with no gate at
    all.
    """
    from ..client_types import LEVEL_VA_CASHOUT
    from ..letter_variants import variant_for

    if surface != "letters" or level != LEVEL_VA_CASHOUT:
        return None
    return variant_for(
        _letter_pain_point_impact(user_id),
        (context.get("calculated_data") or {}).get("display") or {},
    )


def prepare_book_context(
    user_id, get_user_financial_data_func, *, for_pdf_book=False, surface="book"
):
    """
    Prepare common context for book generation functions.

    Args:
        user_id: User ID
        get_user_financial_data_func: Function to get user financial data
        for_pdf_book: When True, apply book-only copy (e.g. Conventional variant).

    Returns:
        Dictionary with prepared context
    """
    import datetime

    context = get_user_financial_data_func(user_id)

    # ISA-07: an IRRRL that fails VA's net tangible benefit test is not an
    # offer, so no book, letter, one-pager, rebuttal or envelope presents it.
    # IrrrlNotOfferedMiddleware turns this into a 409 page giving the reasons;
    # the bulk generators skip the client. Checked first: when the IRRRL is not
    # an offer at all, the missing inputs below are beside the point.
    from sales_app.input_requirements import require
    from sales_app.services import (
        raise_if_irrrl_not_offered,
        raise_if_quote_unavailable,
    )

    raise_if_irrrl_not_offered(context.get("calculated_data"), user_id)

    # CALC-09: no printed offer for a quote missing an input it needs. The
    # figures are None by design, and everything below does arithmetic on them.
    # Every input this document needs (the quote's, the name and address, the
    # loan date the timeline rests on, ...): the same list Data Validation
    # shows the rep (sales_app/input_requirements.py), raised as a 409 that
    # lists it. The quote check after it is the backstop for an input the
    # list does not know yet.
    require(context, surface, user_id)
    raise_if_quote_unavailable(context.get("calculated_data"), user_id)

    # EXSTNGIMPL-359. The Cash Available block the rep configures on the soft
    # pull page never reached the book, so the "Additional" figure -- and the
    # /mo it supports -- were absent from every generated PDF.
    #
    # Built from the SAME function the portal calls, deliberately. The bug was
    # not a wrong formula in the template; it was a second formula. pdf_book
    # computed the figure inline as homeMarketValue - newLoanAmountGoodLoan,
    # which is remaining equity. Once a rep saves a cash request that amount is
    # already INSIDE newLoanAmountGoodLoan, so the PDF moved in the opposite
    # direction: user 246839 asked for $60,000 and the book printed $0.
    # One source of truth is what stops it recurring.
    from sales_app.services import build_cash_available_block

    context["cash_available"] = build_cash_available_block(
        context.get("calculated_data"),
        requested_cash_out=getattr(
            context.get("financial_status"), "requested_cash_out", None
        ),
    )

    context["today"] = datetime.date.today()
    # Set validity date
    today = datetime.date.today()
    two_months_from_now = today + datetime.timedelta(days=60)
    context["valid_through_date"] = two_months_from_now

    context.update(irrrl_schedule(context["today"]))

    # Add credentials to context (pass user_id so duplicate names get unique usernames)
    from ..views import generate_credentials

    user_id = context["user"].user_id if context.get("user") else None
    context.update(
        generate_credentials(
            context["calculated_data"]["userData"],
            user_id=user_id,
        )
    )

    # Rate difference for chart-value: the display layer's, 3 decimals.
    calculated = context["calculated_data"]["calculatedData"]
    display = context["calculated_data"].get("display") or figures.build_display(
        context["calculated_data"]
    )
    reduction = display.get("effectiveRateReduction")
    rate_diff = 0.0 if reduction in (None, "") else float(reduction)
    context["rate_difference_display"] = (
        "0.000%" if reduction in (None, "") else f"{reduction}%"
    )
    context["rate_diff"] = rate_diff
    context["show_effective_rate_benefit"] = show_effective_rate_benefit_from_totals(
        calculated, rate_diff
    )

    # Calculate user age from birth date
    context["current_age"] = calculate_age_from_birth_date(context["user"].birth_date)
    # The age the client is debt-free at, today and with GoodLoan: their age
    # plus the whole years the pages print.
    years = display.get("years") or {}
    for key, term in (
        ("age_at_current_payoff", "remainingTermCurrentMortgage"),
        ("age_at_goodloan_payoff", "termGoodLoanSavingsApplied"),
    ):
        context[key] = (
            context["current_age"] + years[term]
            if context["current_age"] is not None and isinstance(years.get(term), int)
            else ""
        )

    from datetime import date

    current_year = date.today().year
    # ISA-06: the remaining term is 0 for a loan past its term and None for an
    # unknown or future loan date. Both used to crash here -- None in the
    # division by 12, 0 in the division by the year span below.
    _timeline = context["calculated_data"]["calculatedData"]
    payoff_year = current_year + int(
        round((_timeline.get("remainingTermCurrentMortgage") or 0) / 12.0)
    )
    pointer_year = current_year + int(
        round(max(_timeline.get("termGoodLoanSavingsApplied") or 0, 0) / 12.0)
    )
    tick_years = list(range(current_year + 5, payoff_year + 1, 5))
    # A mortgage paid off within the year has no span to place the pointer on
    # (it divided by zero); the pointer sits at the end.
    percent_year = (
        (pointer_year - current_year) * 100 / (payoff_year - current_year)
        if payoff_year > current_year
        else 100
    )

    year_span = payoff_year - current_year

    tick_years_with_positions = []
    for year in tick_years:
        position = ((year - current_year) / year_span) * 100 if year_span > 0 else 0
        tick_years_with_positions.append({"year": year, "position": position})

    context["current_year"] = current_year
    context["tick_years"] = tick_years
    context["tick_years_with_positions"] = tick_years_with_positions
    context["payoff_year"] = payoff_year
    context["pointer_year"] = pointer_year
    context["percent_year"] = percent_year
    context["remaing_percent"] = 100 - percent_year

    # Prepare chart breakdowns in backend (filter out zero-percent items)
    calculated_data = context["calculated_data"].get("calculatedData", {})
    financial_data = context["calculated_data"].get("financialData", {})

    # Balances breakdown
    total_balance = float(calculated_data.get("totalCurrentBalance") or 0) or 0.0
    revolving_balance = float(financial_data.get("revolvingDebt") or 0) or 0.0
    auto_balance = float(financial_data.get("autoLoanTotalBalance") or 0) or 0.0
    installment_balance = float(financial_data.get("installmentDebt") or 0) or 0.0

    def pct(part, total):
        # The raw share: geometry and the printed label both come from it.
        if not total:
            return 0.0
        try:
            return float(part) / float(total) * 100
        except Exception:
            return 0.0

    def shares(items):
        """Every debt with a balance or payment stays, however small: "pct"
        is its 1-decimal geometry, "pct_text" the printed whole or "<1"."""
        return [
            {
                **item,
                "pct": float(figures.share_geometry(item["pct"])),
                "pct_text": figures.share_label(item["pct"]),
            }
            for item in items
            if item["pct"] > 0
        ]

    chart_balance = [
        {"label": "revolving", "pct": pct(revolving_balance, total_balance)},
        {"label": "auto", "pct": pct(auto_balance, total_balance)},
        {"label": "installments", "pct": pct(installment_balance, total_balance)},
    ]
    context["chart_balance"] = shares(chart_balance)

    # Payments breakdown
    total_payment = float(calculated_data.get("totalMonthlyPayment") or 0) or 0.0
    revolving_payment = (
        float(financial_data.get("revolvingDebtMonthlyPayment") or 0) or 0.0
    )
    auto_payment = float(financial_data.get("autoLoanMaxPayment") or 0) + float(
        financial_data.get("autoLoanMaxPayment2") or 0
    )
    installment_payment = max(
        float(financial_data.get("installmentTotalMonthlyPayment") or 0),
        float(financial_data.get("installmentEstimatedMonthlyPayment") or 0),
    )

    chart_payment = [
        {"label": "revolving", "pct": pct(revolving_payment, total_payment)},
        {"label": "auto", "pct": pct(auto_payment, total_payment)},
        {"label": "installments", "pct": pct(installment_payment, total_payment)},
    ]
    context["chart_payment"] = shares(chart_payment)

    # Create sorted payment data for rebuttals template
    mortgage_payment = float(financial_data.get("mortgageMonthlyPayment") or 0) or 0.0

    sorted_payments = [
        {
            "value": mortgage_payment,
            "label": "first mortgage payment",
            "description": "first<br>mortgage<br>payment",
        },
        {
            "value": auto_payment,
            "label": "auto loan payments",
            "description": "auto loan<br>payments",
        },
        {
            "value": revolving_payment,
            "label": "revolving payments",
            "description": "revolving<br>payments",
        },
        {
            "value": installment_payment,
            "label": "installment payments",
            "description": "installment<br>payments",
        },
    ]

    # Sort by value from big to small; drop zero-value slices
    # Whole dollars, as display prints the same payments (figures.money).
    sorted_payments = [
        {**p, "value": figures.money(p["value"])}
        for p in sorted_payments
        if p["value"] > 0
    ]
    sorted_payments.sort(key=lambda x: x["value"], reverse=True)
    context["sorted_payments"] = sorted_payments

    # Prepare SVG pie chart data
    svg_chart_data = prepare_svg_pie_chart_data(
        context["chart_balance"], context["chart_payment"]
    )
    context.update(svg_chart_data)

    # Client Type
    level = financial_data.get("level")
    context["client_type"] = level

    variant = letter_variant_for(surface, level, user_id, context)
    if variant is not None:
        context["letter_variant"] = variant

    from ..print_copy import build_print_copy_context
    from ..services import va_funding_fee_waived

    # EXSTNGIMPL-390. The legal page's VA funding fee note must match what the
    # engine did: it adds the fee unless the borrower is recorded as exempt,
    # and it reads that from these two financial_status columns.
    financial_status = context.get("financial_status")
    context.update(
        build_print_copy_context(
            level,
            for_pdf_book=for_pdf_book,
            va_funding_fee_waived=va_funding_fee_waived(
                getattr(financial_status, "disability_verified", None),
                getattr(financial_status, "va_funding_fee_exempt", None),
            ),
        )
    )

    # EXSTNGIMPL-389. The legal page's TILA example (rate, APR, payment) for
    # both books, from the product's base rate -- the base_rates value the
    # portal's Update button sets, FHA overlay included, as the pricing used it.
    # DSCR keeps the static example: its book is being rebuilt separately
    # (EXSTNGIMPL-288), so it is not repriced here.
    from ..tila_example import build_tila_example

    context["tila_example"] = build_tila_example(
        None
        if context.get("print_variant") == "dscr"
        else calculated_data.get("baseGoodloanRate")
    )

    # EXSTNGIMPL-396. The savings equation, cash-available equation, payment
    # share, "accounts paid off" and low-rate copy, each from the figures the
    # page prints beside it.
    from ..ssp_figures import build_ssp_context

    context.update(
        build_ssp_context(calculated_data, financial_data, context["chart_payment"])
    )

    # EXSTNGIMPL-290 + the DSCR parity fix (2026-10-22). Every DSCR surface
    # -- the second letter's pages 3 and 4, and the regular and short books'
    # cash page for a DSCR client -- prints the DSCR dashboard's own plan
    # (dscr_book.plan_context), so no two documents quote different numbers
    # for the same client.
    #
    # Behind the variant check because the plan is a query: only a DSCR
    # client pays for it, and every other client type reaches `return` with
    # the context it had before.
    _attach_dscr_book_context(context, user_id)

    return context


def _attach_dscr_book_context(context, user_id):
    """The DSCR figures a DSCR client's documents print: the second letter's
    pages 3 and 4 and the regular and short books' cash page. All of them
    come from the DSCR dashboard's plan (dscr_book.plan_context).

    Its own function so it can be tested without the rest of
    prepare_book_context, which needs a database for everything else it does.
    Returns nothing; it adds to `context` in place, and adds nothing at all
    for any other client type.
    """
    if context.get("print_variant") != "dscr":
        return

    from .. import dscr_book

    payload = context.get("calculated_data") or {}
    calculated_data = payload.get("calculatedData", {})
    financial_data = payload.get("financialData", {})

    # Portfolio, debts, plan terms, cash flow and cash available: the DSCR
    # dashboard's plan, priced from the DSCR rate sheets -- not the consumer
    # engine's newRateGoodLoan.
    plan = dscr_book.plan_context(user_id, payload)
    context.update(plan)
    summary = plan["dscr_portfolio"]
    cash = plan["dscr_cash"]
    context["dscr_tax"] = dscr_book.tax_deduction_summary(
        calculated_data, financial_data
    )
    context["dscr_expansion"] = dscr_book.expansion_summary(summary, cash)


def process_clickable_links(html_string, clickable):
    """
    Process clickable links in HTML based on clickable parameter.

    Args:
        html_string: HTML content
        clickable: Boolean indicating if links should be clickable

    Returns:
        Processed HTML string
    """
    if not clickable:
        # Remove href="..." and onclick="..." from <a ...> tags
        html_string = re.sub(r'(<a[^>]+)\s+href="[^"]*"', r"\1", html_string)
    return html_string


def calculate_svg_pie_chart_paths(
    data,
    radius=120,
    center_x=150,
    center_y=150,
    chart_type="balance",
    pattern_id="diagonal-stripe-pattern",
):
    """
    Calculate SVG paths for pie chart slices.

    Args:
        data: List of dictionaries with 'pct' and 'label' keys
        radius: Radius of the pie chart
        center_x: X coordinate of the center
        center_y: Y coordinate of the center
        chart_type: "balance" or "payment" to determine color scheme

    Returns:
        List of dictionaries with SVG path data and icon positions
    """
    # Icon mapping
    icon_mapping = {
        "revolving": "images/icons/white-card-icon.svg",
        "auto": "images/icons/white-car-icon.svg",
        "installments": "images/icons/white-label-icon.svg",
        "second_mortgage": "images/icons/white-home-icon.svg",
        "mortgage": "images/icons/white-home-icon.svg",
    }

    paths = []
    current_angle = -90  # Start from top

    for item in data:
        # Calculate angle for this slice
        angle = (item["pct"] / 100) * 360
        end_angle = current_angle + angle

        # Convert to radians
        start_rad = math.radians(current_angle)
        end_rad = math.radians(end_angle)

        # Calculate start and end points
        x1 = center_x + radius * math.cos(start_rad)
        y1 = center_y + radius * math.sin(start_rad)
        x2 = center_x + radius * math.cos(end_rad)
        y2 = center_y + radius * math.sin(end_rad)

        # Large arc flag (1 if angle > 180 degrees)
        large_arc_flag = 1 if angle > 180 else 0

        # Create SVG path
        path = f"M {center_x} {center_y} L {x1} {y1} A {radius} {radius} 0 {large_arc_flag} 1 {x2} {y2} Z"

        # Calculate icon position (center of slice)
        mid_angle = current_angle + angle / 2
        mid_rad = math.radians(mid_angle)
        icon_distance = radius * 0.75  # Position icon a little further out
        icon_x = (
            center_x + icon_distance * math.cos(mid_rad) - 17.5
        )  # 17.5 = half of 35px icon width
        icon_y = (
            center_y + icon_distance * math.sin(mid_rad) - 17.5
        )  # 17.5 = half of 35px icon height

        # Add SVG data to item
        item["svg_path"] = path
        item["icon_x"] = icon_x
        item["icon_y"] = icon_y
        item["icon_path"] = icon_mapping.get(
            item["label"], "images/icons/white-home-icon.svg"
        )

        # Set colors based on chart type
        if item["label"] == "mortgage":
            item["color"] = "#EAF1F7"
            item["pattern_id"] = None
        else:
            if chart_type == "balance":
                # Balance chart uses pattern fill
                item["color"] = "#FF4343"
                item["pattern_id"] = pattern_id
            else:
                # Payment chart uses solid color
                item["color"] = "#FF4343"
                item["pattern_id"] = None

        paths.append(item)
        current_angle = end_angle

    return paths


def prepare_svg_pie_chart_data(chart_balance, chart_payment):
    """
    Prepare SVG pie chart data for both balance and payment charts.

    Args:
        chart_balance: List of balance chart data
        chart_payment: List of payment chart data

    Returns:
        Dictionary with prepared SVG chart data
    """
    # Calculate remaining percentages for mortgage
    balance_remaining = 100 - sum(item["pct"] for item in chart_balance)
    payment_remaining = 100 - sum(item["pct"] for item in chart_payment)

    # Add mortgage data to both charts
    balance_data = chart_balance + [
        {
            "label": "mortgage",
            "pct": balance_remaining,
            "pct_text": figures.share_label(balance_remaining),
        }
    ]
    payment_data = chart_payment + [
        {
            "label": "mortgage",
            "pct": payment_remaining,
            "pct_text": figures.share_label(payment_remaining),
        }
    ]

    # Calculate SVG paths for both charts
    balance_with_svg = calculate_svg_pie_chart_paths(balance_data, chart_type="balance")
    payment_with_svg = calculate_svg_pie_chart_paths(payment_data, chart_type="payment")

    # Separate mortgage data for template
    balance_mortgage = balance_with_svg[-1]
    payment_mortgage = payment_with_svg[-1]

    return {
        "chart_balance": balance_with_svg[:-1],  # Exclude mortgage from main list
        "chart_payment": payment_with_svg[:-1],  # Exclude mortgage from main list
        "balance_remaining": balance_remaining,
        "payment_remaining": payment_remaining,
        "balance_mortgage_svg_path": balance_mortgage["svg_path"],
        "payment_mortgage_svg_path": payment_mortgage["svg_path"],
        "balance_mortgage_icon_x": balance_mortgage["icon_x"],
        "balance_mortgage_icon_y": balance_mortgage["icon_y"],
        "payment_mortgage_icon_x": payment_mortgage["icon_x"],
        "payment_mortgage_icon_y": payment_mortgage["icon_y"],
    }
