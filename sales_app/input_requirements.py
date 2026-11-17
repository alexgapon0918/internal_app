"""Every input each surface needs, and what one client is missing or assuming.

Salvador, 2026-10-19: "THE VALIDATION WORKFLOW SHOULD ADDRESS ALL MISSING
FIELDS FOR DASH AND PRINT CREATION." This module is that list. It names every
client input a surface needs (the client dashboard, the rep profile's quote,
each printed document, the emails and the mailer export), decides per client
which are MISSING (the surface is blocked) or ASSUMED (priced on a stated
stand-in and flagged), and says how a rep resolves each one.

Three readers, one answer:
  * Data Validation on the client page lists every item with its actions
    (partials/input_checklist.html), so the rep fixes the file in one place.
  * Each printed document, email and the mailer export calls require() /
    blockers_for() for its own surface: a missing input raises InputsMissing
    and QuoteUnavailableMiddleware renders the same list as a 409 page.
  * Tests and the backtest read build_report() directly.

What the quote needs is read from the ENGINE'S OUTPUT (calculatedData
quoteUnavailableInputs / quoteAssumedInputs), never re-derived here: the
engine already resolves the home value from every source it knows (a rep's
entry, the property record, the file), so whatever home-value source is added
to the engine later (auto-fill, an AVM blend) clears the blocker here with no
change to this file. Inputs the engine does not judge (name, address, dates)
are read from the raw rows, where NULL is still distinguishable from 0.

The client dashboard is a separate service (lambdas/getgoodloanaiuser). It
reads users.* and the LOWEST financial_status_id per client, and refuses a
client with 422 when any of its required columns is NULL, or 500s on a NULL
FICO / GoodLoan term. Its requirements are judged on that row, so a client
whose profile is fine can still be listed as blocked on the dashboard.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Sequence

from django.urls import reverse

from sales_app.services import QuoteUnavailable, is_known_positive

MISSING = "missing"
ASSUMED = "assumed"

# ------------------------------------------------------------------ surfaces
# key -> label. Order is the order the checklist shows them in.
SURFACES = {
    "dashboard": "Client dashboard",
    "profile": "Rep profile quote",
    "book": "Book",
    "short_book": "Short book",
    "dscr_book": "DSCR book",
    "spread": "Spreads",
    "one_pagers": "One-pagers",
    "rebuttals": "Rebuttals",
    "letters": "Letters (2nd, 3rd)",
    "letters_age": "Letters (4th, 5th)",
    "envelopes": "Envelopes",
    "customer_pdf": "Customer PDF",
    "qr_pdf": "QR code PDF",
    "email": "Main email",
    "book_email": "Book email",
    "mailer": "Mailer export",
}

# Every document built on the shared book context (pdf_utils.prepare_book_context).
# Envelopes are in it: they print only a name and address, but they are built
# from the same context, which needs a priced quote and a remaining term.
BOOK_CONTEXT = (
    "book",
    "short_book",
    "dscr_book",
    "spread",
    "one_pagers",
    "rebuttals",
    "letters",
    "letters_age",
    "envelopes",
)
# Every surface that prints or sends the GoodLoan offer.
QUOTE = ("profile",) + BOOK_CONTEXT + ("customer_pdf", "email", "book_email", "mailer")
# Everything a person receives with their name on it.
NAMED = BOOK_CONTEXT + ("customer_pdf", "qr_pdf", "email", "book_email", "mailer")
# Everything mailed or printed with the client's address.
MAILED = BOOK_CONTEXT + ("customer_pdf", "qr_pdf", "mailer")

# url name -> surface, for the documents that call require() by request.
SURFACE_BY_URL_NAME = {
    "generate_pdf_book": "book",
    "download_pdf_book": "book",
    "generate_pdf_short_book": "short_book",
    "download_pdf_short_book": "short_book",
    "generate_pdf_dscr_book": "dscr_book",
    "download_pdf_dscr_book": "dscr_book",
    "generate_pdf_spread_big": "spread",
    "download_pdf_spread_big": "spread",
    "generate_pdf_spread_small": "spread",
    "download_pdf_spread_small": "spread",
    "generate_image_spread": "spread",
    "download_image_spread": "spread",
    "generate_one_pagers": "one_pagers",
    "download_one_pagers": "one_pagers",
    "generate_rebuttals": "rebuttals",
    "download_rebuttals_pdf": "rebuttals",
    "generate_second_letter": "letters",
    "download_second_letter": "letters",
    "generate_third_letter": "letters",
    "download_third_letter": "letters",
    "generate_fourth_letter": "letters_age",
    "download_fourth_letter": "letters_age",
    "generate_fifth_letter": "letters_age",
    "download_fifth_letter": "letters_age",
    "generate_pdf": "customer_pdf",
    "generate_simple_qr_pdf": "qr_pdf",
    "generate_email": "email",
    "generate_book_email": "book_email",
}
for _n in ("first", "second", "third", "fourth", "fifth"):
    SURFACE_BY_URL_NAME[f"generate_{_n}_envelope"] = "envelopes"
    SURFACE_BY_URL_NAME[f"download_{_n}_envelope"] = "envelopes"


# ------------------------------------------------------------------- the list
@dataclass
class Action:
    label: str
    url: str


@dataclass
class Item:
    """One input this client is missing or assuming."""

    key: str
    label: str
    status: str  # MISSING | ASSUMED
    detail: str
    blocks: List[str] = field(default_factory=list)  # surface keys
    actions: List[Action] = field(default_factory=list)
    value: str = ""  # what the quote used, for an assumed input

    @property
    def blocking(self) -> bool:
        return bool(self.blocks)

    @property
    def blocks_labels(self) -> List[str]:
        return [SURFACES[s] for s in SURFACES if s in self.blocks]


@dataclass
class Report:
    user_id: Optional[int]
    items: List[Item] = field(default_factory=list)

    def blockers_for(self, surface: str) -> List[Item]:
        return [item for item in self.items if surface in item.blocks]

    def assumed_for(self, surface: str) -> List[Item]:
        return [
            i for i in self.items if i.status == ASSUMED and surface not in i.blocks
        ]

    @property
    def blockers(self) -> List[Item]:
        return [item for item in self.items if item.blocking]

    @property
    def assumed(self) -> List[Item]:
        return [item for item in self.items if not item.blocking]

    @property
    def blocked_surfaces(self) -> List[str]:
        return [s for s in SURFACES if self.blockers_for(s)]

    @property
    def blocked_labels(self) -> List[str]:
        return [SURFACES[s] for s in self.blocked_surfaces]

    @property
    def surface_rows(self):
        """(label, [blocking item labels]) per surface, for the checklist."""
        return [
            (SURFACES[s], [i.label for i in self.blockers_for(s)]) for s in SURFACES
        ]

    def __bool__(self):
        return bool(self.items)


class InputsMissing(QuoteUnavailable):
    """A surface was requested for a client missing an input it needs."""

    def __init__(self, user_id, surface, items: Sequence[Item]):
        self.surface = surface
        self.items = list(items)
        super().__init__(user_id, [item.label for item in self.items])


# ------------------------------------------------------------------- reading
def _blank(value) -> bool:
    return value is None or str(value).strip() in ("", "0", "None")


def _flag(value) -> bool:
    """A pipeline boolean: True only when it says so (NULL is "never evaluated")."""
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("true", "t", "1", "yes")


def _bad_date(value) -> bool:
    """NULL, 0, '0' or something no reader can parse as a date."""
    if _blank(value):
        return True
    text = str(value).strip()
    return not any(ch.isdigit() for ch in text) or text in ("0", "00000000")


def dashboard_row(user_id, fallback=None):
    """The financial_status row the client dashboard serves: the lowest id."""
    from sales_app.models import FinancialStatus

    if user_id is None:
        return fallback
    try:
        return (
            FinancialStatus.objects.filter(user_id=user_id)
            .order_by("financial_status_id")
            .first()
        ) or fallback
    except Exception:  # noqa: BLE001 - the checklist must never break a page
        return fallback


def _links(user_id):
    if user_id is None:
        return {}
    edit = reverse("user_edit", args=[user_id])
    return {
        "edit": lambda name: f"{edit}?focus={name}",
        "title": f"{edit}?focus=titleFillButton",
        "soft_pull": reverse("soft_pull_view", args=[user_id]),
        "rate_box": reverse("user_detail", args=[user_id]) + "#percentage-display",
        "base_rates": reverse("base_rates"),
    }


def _edit(links, name, label="Enter it"):
    return [Action(label, links["edit"](name))] if links else []


def _title(links, title_fill, name):
    values = (title_fill or {}).get("values") or {}
    if links and values.get(name) not in (None, ""):
        return [Action(f"Fill from title ({values[name]})", links["title"])]
    return []


def build_report(
    user,
    financial_status,
    calculated_data,
    *,
    title_fill=None,
    provenance_map=None,
    dash_row=None,
) -> Report:
    """Every missing or assumed input for one client.

    ``calculated_data`` is the engine's to_dict() (None when there is no
    financial_status, which blocks every quote surface). ``dash_row`` is the
    row the dashboard serves; looked up when not given. ``title_fill`` is the
    Edit page's offer (views._title_fill_for), which adds "Fill from title".
    """
    user_id = getattr(user, "user_id", None)
    links = _links(user_id)
    report = Report(user_id)
    calc = (calculated_data or {}).get("calculatedData") or {}
    fin = (calculated_data or {}).get("financialData") or {}
    unavailable = list(calc.get("quoteUnavailableInputs") or [])
    assumed = dict(calc.get("quoteAssumedInputs") or {})
    fs = financial_status
    dash = dash_row if dash_row is not None else dashboard_row(user_id, fs)
    prov = provenance_map or {}
    add = report.items.append

    if fs is None:
        add(
            Item(
                "financial_status",
                "Financial record",
                MISSING,
                "This client has no financial record, so nothing can be priced.",
                blocks=["dashboard", *QUOTE],
            )
        )
        _people_items(report, user, links)
        return report

    def dash_blank(column):
        return dash is not None and getattr(dash, column, None) is None

    # Home value: the engine's resolved figure (rep entry, property record,
    # file). The dashboard reads the file column on its own row only.
    dash_home = getattr(dash, "home_market_value", None) if dash is not None else None
    dash_home_bad = dash is not None and not is_known_positive(dash_home)
    if "homeMarketValue" in unavailable or dash_home_bad:
        blocks = (list(QUOTE) if "homeMarketValue" in unavailable else []) + (
            ["dashboard"] if dash_home_bad else []
        )
        detail = (
            "No home value on file, from the rep, the property record or the credit file."
            if "homeMarketValue" in unavailable
            else "The profile has a home value, but the client dashboard reads the file's "
            "own column, which is blank. Save the value on the Edit page."
        )
        add(
            Item(
                "homeMarketValue",
                "Home value",
                MISSING,
                detail,
                blocks=blocks,
                actions=_edit(links, "home_market_value")
                + _title(links, title_fill, "home_market_value"),
            )
        )

    # Base rate: none for the product (or no product level), and no rate set
    # for this file or quoted. The dashboard prices from base_rates too.
    if "baseRate" in unavailable:
        reason = calc.get("baseRateMissingReason") or "No base rate"
        actions = []
        if links:
            actions = [
                Action("Set this client's rate", links["rate_box"]),
                Action("Base Rates page", links["base_rates"]),
            ]
        add(
            Item(
                "baseRate",
                reason,
                MISSING,
                "Nothing prices this quote: no product base rate, no rate set for this "
                "file, no quoted rate. No rate is assumed.",
                blocks=["dashboard", *QUOTE],
                actions=actions,
            )
        )

    # FICO: assumed at 620 in the app; the dashboard has no fallback.
    if "fico" in assumed or _blank(getattr(user, "fico", None)):
        actions = (
            [Action("Run soft pull", links["soft_pull"])] if links else []
        ) + _edit(links, "fico")
        add(
            Item(
                "fico",
                "FICO score",
                ASSUMED,
                f"No FICO on file. The quote is priced at {assumed.get('fico', 620)} and "
                "says so. A soft pull copies its score in automatically.",
                blocks=["dashboard"],
                actions=actions,
                value=str(assumed.get("fico", 620)),
            )
        )

    # Terms: 360 months when blank. The dashboard defaults the mortgage term
    # itself but 500s on a blank GoodLoan term.
    if "mortgageTermLength" in assumed:
        add(
            Item(
                "mortgageTermLength",
                "Mortgage term",
                ASSUMED,
                "No term on the current mortgage. Priced as 360 months.",
                actions=_edit(links, "mortgage_current_term_length")
                + _title(links, title_fill, "mortgage_current_term_length"),
                value="360 months",
            )
        )
    if "newTermWithGoodloan" in assumed or dash_blank("new_term_with_goodloan"):
        add(
            Item(
                "newTermWithGoodloan",
                "GoodLoan term",
                ASSUMED,
                "No GoodLoan term on file. Priced as 360 months.",
                blocks=["dashboard"] if dash_blank("new_term_with_goodloan") else [],
                actions=_edit(links, "new_term_with_goodloan"),
                value="360 months",
            )
        )

    # Original loan date: the remaining term, payoff year and every book
    # timeline rest on it; the dashboard requires it.
    date_missing = _bad_date(getattr(fs, "original_loan_date", None)) and _bad_date(
        fin.get("originalLoanDate")
    )
    if date_missing or dash_blank("original_loan_date"):
        add(
            Item(
                "originalLoanDate",
                "Original loan date",
                MISSING,
                "No origination date, so there is no remaining term or payoff year.",
                blocks=(list(BOOK_CONTEXT) if date_missing else [])
                + (["dashboard"] if dash_blank("original_loan_date") else []),
                actions=_edit(links, "original_loan_date")
                + _title(links, title_fill, "original_loan_date"),
            )
        )
    elif _flag(getattr(fs, "original_loan_date_imputed", None)):
        add(
            Item(
                "originalLoanDate",
                "Original loan date",
                ASSUMED,
                "The import filled this date with a median of similar clients; it was not "
                "reported.",
                actions=_edit(links, "original_loan_date")
                + _title(links, title_fill, "original_loan_date"),
                value=str(fin.get("originalLoanDate") or ""),
            )
        )

    # Current mortgage rate: an unknown rate is priced at its era's rate by the
    # engine (EXSTNGIMPL-315); the import may also have filled a median.
    raw_rate = getattr(fs, "mortgage_current_rate", None)
    rate_estimated = (
        getattr(prov.get("mortgageCurrentRate"), "key", None) == "estimated"
    )
    dash_rate_bad = dash is not None and (
        getattr(dash, "mortgage_current_rate", None) is None
        or float(getattr(dash, "mortgage_current_rate") or 0) < 0
    )
    if (
        not is_known_positive(raw_rate)
        or float(raw_rate or 0) < 1
        or _flag(getattr(fs, "mortgage_current_rate_imputed", None))
        or rate_estimated
        or dash_rate_bad
    ):
        add(
            Item(
                "mortgageCurrentRate",
                "Current mortgage rate",
                ASSUMED,
                "The rate was not reported; the quote uses an estimate"
                + (
                    " (filled by the import)"
                    if _flag(getattr(fs, "mortgage_current_rate_imputed", None))
                    else ""
                )
                + ".",
                blocks=["dashboard"] if dash_rate_bad else [],
                actions=_edit(links, "mortgage_current_rate")
                + _title(links, title_fill, "mortgage_current_rate"),
                value=(
                    f"{fin.get('mortgageCurrentRate')}%"
                    if fin.get("mortgageCurrentRate")
                    else ""
                ),
            )
        )

    # Mortgage balance and payment: NULL (not 0, a real paid-off figure) is
    # unknown. The quote replaces this mortgage, so it cannot be priced.
    for column, key, label, name in (
        (
            "mortgage_overall_balance",
            "mortgageOverallBalance",
            "Mortgage balance",
            "mortgage_total_balance",
        ),
        (
            "mortgage_monthly_payment",
            "mortgageMonthlyPayment",
            "Mortgage payment",
            "mortgage_monthly_payment",
        ),
    ):
        app_missing = getattr(fs, column, None) is None and not _purchase(fs)
        if app_missing or dash_blank(column):
            add(
                Item(
                    key,
                    label,
                    MISSING,
                    f"No {label.lower()} on file, so the debt the loan replaces is unknown.",
                    blocks=(list(QUOTE) if app_missing else [])
                    + (["dashboard"] if dash_blank(column) else []),
                    actions=_edit(links, name),
                )
            )

    # Dashboard-only requirements (its REQUIRED_FIELDS).
    for column, key, label, name in (
        (
            "original_loan_amount",
            "originalLoanAmount",
            "Original loan amount",
            "original_loan_amount",
        ),
        ("purchase_date", "purchaseDate", "Purchase date", "purchase_date"),
    ):
        book_missing = key == "purchaseDate" and _bad_date(getattr(fs, column, None))
        if dash_blank(column) or book_missing:
            add(
                Item(
                    key,
                    label,
                    MISSING,
                    "The client dashboard refuses a file without it."
                    + (" The book prints the purchase year." if book_missing else ""),
                    blocks=(["dashboard"] if dash_blank(column) else [])
                    + (["book", "book_email"] if book_missing else []),
                    actions=_edit(links, name) + _title(links, title_fill, name),
                )
            )

    _people_items(report, user, links)
    return report


def _purchase(fs) -> bool:
    try:
        return int(getattr(fs, "level", 0) or 0) == 7
    except (TypeError, ValueError):
        return False


def _people_items(report, user, links):
    """Name, mailing address and birth date, read from the client record."""
    add = report.items.append
    if user is None:
        return
    if _blank(user.first_name) or _blank(user.last_name):
        add(
            Item(
                "name",
                "Client name",
                MISSING,
                "First and last name are needed on " "everything the client receives.",
                blocks=list(NAMED),
                actions=_edit(links, "first_name"),
            )
        )
    missing_addr = [
        label
        for column, label in (
            ("address", "street"),
            ("city", "city"),
            ("state", "state"),
            ("zip_code", "ZIP"),
        )
        if _blank(getattr(user, column, None))
    ]
    if missing_addr:
        add(
            Item(
                "mailingAddress",
                "Mailing address",
                MISSING,
                "Missing " + ", ".join(missing_addr) + ".",
                blocks=list(MAILED),
                actions=_edit(links, "address"),
            )
        )
    if _blank(getattr(user, "birth_date", None)):
        add(
            Item(
                "birthDate",
                "Birth date",
                MISSING,
                "The one-pagers and the 4th and 5th letters print the client's age.",
                blocks=["one_pagers", "letters_age"],
                actions=_edit(links, "birth_date"),
            )
        )


# ------------------------------------------------------------------ gating
def report_for_context(context, **kwargs) -> Report:
    return build_report(
        context.get("user"),
        context.get("financial_status"),
        context.get("calculated_data"),
        **kwargs,
    )


def require(context, surface, user_id=None):
    """Raise InputsMissing when ``surface`` cannot be built for this client."""
    # The dashboard row is not looked up here: no document depends on it.
    report = report_for_context(context, dash_row=context.get("financial_status"))
    blockers = report.blockers_for(surface)
    if blockers:
        uid = (
            user_id
            if user_id is not None
            else getattr(context.get("user"), "user_id", None)
        )
        raise InputsMissing(uid, surface, blockers)
    return report


def surface_for_request(request) -> Optional[str]:
    match = getattr(request, "resolver_match", None)
    return SURFACE_BY_URL_NAME.get(getattr(match, "url_name", None)) if match else None
