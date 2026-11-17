"""Cross-surface parity: every printed figure equals the engine's.

One client, every surface a rep or client reads (portal, soft pull, client
list, book, short book, customer PDF / IRRRL sheet, letters, envelopes,
one-pagers, rebuttals, spreads, both emails, the mailer row, the 15-year
panel, the DSCR book and dashboard), rendered through the real views. Each
surface's printed figures are read back out of the HTML and compared with
get_user_financial_data's calculatedData, rounded to the precision the
surface printed. A figure that differs is a Finding naming the surface, the
figure, what was printed and what the engine says, classed "real" or
"rounding-only".

Reading the HTML: a `data-figure="<name>"` hook wins where a template has
one; otherwise the figure is found by the copy printed around it (FIGURES
below). Only the printed text is read -- <script>, <style>, comments and
form inputs are skipped. hook_plan() lists, by template line, where each
figure is printed without a hook (sales_app/data/surface_parity_hooks.json).
Comparing printed text, not context values, is what keeps this working both
before and after sales_app/figures.py (round-once) lands: whatever rounds
the figure, the reader sees the same digits a client does.

Callers: sales_app/tests/test_surface_parity.py (fixtures) and
`manage.py check_surface_parity` (real clients, read-only).
"""

import inspect
import re
import traceback
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.base import SessionBase
from django.db import connections, transaction
from django.http import Http404
from django.template.loader import render_to_string
from django.test import RequestFactory

# --------------------------------------------------------------------------
# The canonical figures.
#
#   key     calculatedData key, or a function of calculatedData -- the value
#           every surface must print (times `scale`).
#   kind    "money" ($...), "pct" (...%), "years" (a bare number).
#   labels  regexes over a surface's visible text (whitespace collapsed,
#           matched case-insensitively). {v} is the printed figure, {n} any
#           other number in between. Each pattern pins the figure by the copy
#           around it: a label with the number right beside it, or a table
#           row read by position. Copy that could name two figures (the
#           book's "current plan" column next to the GoodLoan one) is pinned
#           by its neighbours, never guessed at.
#   abs     compare magnitudes (the PDF prints years saved as "-10.6 Years").
#   display where the round-once display layer holds this figure (see
#           expected_value); figures it lacks fall back to the raw value.
#   dscr    True: DSCR clients only (their figures come from the DSCR
#           dashboard's projection, not calculatedData). A label starting
#           "~" is skipped for DSCR clients: the client page reuses the same
#           headings ("Monthly Payments GoodLoan") for portfolio figures.
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Figure:
    name: str
    key: object
    kind: str
    labels: tuple
    scale: int = 1
    abs: bool = False
    dscr: bool = False
    # Where calculated_data["display"] (sales_app/figures.py, round-once) has
    # this figure, already rounded by the one rule: a display key, or a
    # function of the display dict. None: the display key is `key` itself.
    display: object = None
    # The CSV export carries rates as fractions (round-once: the effective
    # rate too); this rescales a numeric mailer value to the printed unit.
    mailer_scale: int = None


def _diff(a, b):
    def get(calc):
        x, y = _num(calc.get(a)), _num(calc.get(b))
        return None if x is None or y is None else x - y

    return get


def _first(key, fallback):
    """calc[key] when the engine has it (round-once's new keys), else
    fallback(calc) -- the same definition, before that branch lands."""

    def get(calc):
        value = calc.get(key)
        return fallback(calc) if value is None else value

    return get


def _diff_or_first(a, b):
    def get(calc):
        x = _num(calc.get(a))
        return None if x is None else x - (_num(calc.get(b)) or 0)

    return get


def _sum(*keys):
    def get(calc):
        values = [_num(calc.get(key)) for key in keys]
        return None if values[0] is None else sum(v or 0 for v in values)

    return get


def _dscr(path):
    """A figure off the DSCR dashboard's projection (engine_calc puts it at
    calc["_dscr"])."""

    def get(calc):
        node = calc.get("_dscr")
        for part in path.split("."):
            if node is None:
                return None
            node = (
                node.get(part) if isinstance(node, dict) else getattr(node, part, None)
            )
        return node

    return get


def _months_as_years(key):
    def get(calc):
        months = _num(calc.get(key))
        return None if months is None else months / 12

    return get


FIGURES = (
    Figure(
        "current_total_payment",
        "totalMonthlyPayment",
        "money",
        (
            r"~Monthly payments Now {v}",
            r"Total With Mortgage {n} {v}",
            r"{v} TOTAL CURRENT MONTHLY PAYMENTS",
            r"{v} Your TOTAL Payments",
            r"Total Monthly (?:Liability )?Payments {v}",
            r"You.re paying {v}",
            r"You are paying {v}",
        ),
    ),
    Figure(
        "new_total_payment",
        "newTotalMonthlyPayment",
        "money",
        (
            r"~Monthly Payments GoodLoan {v}",
            r"Total Monthly (?:Liability )?Payments {n} {v}",
        ),
    ),
    Figure(
        "new_mortgage_payment",
        "newMortgagePaymentGoodLoan",
        "money",
        (
            r"{v} GOODLOAN PAYMENT",
            r"Amount Going Towards Mortgage {n} {v}",
            r"Monthly Mortgage Payment \(with taxes & insurance\) {n} {v}",
            r"New mortgage payment - {v}",
            r"One payment of {v}",
        ),
    ),
    Figure(
        "new_principal_interest",
        # The engine's "NoEscrow" payment carries an FHA client's monthly MIP;
        # principal and interest is that payment less the MIP.
        _diff_or_first("newPaymentGoodLoanNoEscrow", "fhaMonthlyMip"),
        "money",
        (r"Monthly principal and interest {v}",),
        display=_diff_or_first("newPaymentGoodLoanNoEscrow", "fhaMonthlyMip"),
    ),
    Figure(
        "leftover_payment_total",
        # Everything still paid outside the new loan: the leftover and
        # unticked debts, plus the first mortgage a second lien keeps.
        _sum("totalLeftoverPayment", "keptMortgagePayment"),
        "money",
        (
            r"{v} PAYMENTS ON DEBTS THIS LOAN DOESN.T PAY OFF",
            r"One payment of {n}/mo, plus {v}",
        ),
        display=_sum("totalLeftoverPayment", "keptMortgagePayment"),
    ),
    Figure(
        "unticked_payment",
        "untickedDebtPayment",
        "money",
        (
            r"includes {v} unticked debt",
            r"Debt Not Paid Off \(unticked\) {v}",
        ),
    ),
    Figure(
        "ltv_leftover_payment",
        "leftoverPayment",
        "money",
        (
            r"includes {v} leftover debt",
            r"Amount Going Towards Consumer Debt {n} {v}",
        ),
    ),
    Figure(
        "monthly_savings",
        "totalMonthlySavingsWithTaxes",
        "money",
        (
            r"PAY OFF \+ {n} MONTHLY TAX SAVINGS = {v} TOTAL MONTHLY SAVINGS",
            r"{v} Saved Every Month",
            r"We save you an estimated {v}",
            r"monthly savings {v} Keep more",
            r"(?:dashboard|Tax Deduction) {v} Monthly Savings",
            r"{v} Monthly Savings\*",
            r"can save {v} a month",
            r"on track to save over {v}",
            r"Payoff Timeline Payment Reduction {n} {v}",
            r"(?:save|pick up) {v}/mo",
            r"Save {n} or Save {v}",
            r"estimated savings of {v}",
            r"List savings {v}",
        ),
    ),
    Figure(
        # IRRRL only (ISA-07 / EXSTNGIMPL-290): the mortgage leg alone, escrow on
        # both sides -- not paymentReduction, which adds the debts the skipped
        # payments clear. Product ruling 2026-10-22: two labels, both shown.
        "irrrl_mortgage_payment_reduction",
        "irrrlMortgagePaymentChange",
        "money",
        (r"Mortgage payment reduction {v}",),
        display="irrrlMortgagePaymentChange",
    ),
    Figure(
        "payment_reduction",
        "paymentReduction",
        "money",
        (
            r"(?<!Timeline )Payment Reduction {v}",
            # The email's benefits table: five headers, then five values.
            r"Payoff Timeline Payment Reduction {n} {n} {n} [^$]{1,30}?{v}",
            r"{v} × Payment Reduction",
            r"Monthly payment reduction = {v}",
            r"Estimated {v} Monthly Payment Reduction",
        ),
    ),
    Figure(
        "new_rate",
        "newRateGoodLoan",
        "pct",
        (
            r"Interest Rate Estimated APR {n} {v}",
            r"Interest Rate \(APR\) {n} {v}",
            r"{v} New Lower Rate",
            r"Rate {v} {n} APR \(estimate\)",
        ),
        scale=100,
    ),
    Figure(
        "apr",
        "estimatedAPR",
        "pct",
        (
            r"Interest Rate Estimated APR {n} {n} {v}",
            r"\(APR {v}\)",
            r"APR \(estimate\) {v}",
        ),
        scale=100,
    ),
    Figure(
        "effective_rate",
        "effectiveRateWithGoodLoan",
        "pct",
        (
            r"Effective Rate GoodLoan {v}",
            r"{v} Your Effective Rate",
            r"Effective Rate with Reinvestment of Monthly Savings {n} {v}",
            r"Cash Available {n} Effective Rate {v}",
            r"{v} Effective Rate(?! with)",
            r"This is equal to {v} Pro tip",
            r"could be paying just {v}",
            r"Be Paying {n} or Be Paying {v}",
            r"Pay {n} OR Pay {v}",
            r"blended vs effective rate {v}",
        ),
        mailer_scale=100,
    ),
    Figure(
        "blended_rate",
        "currentBlendedRate",
        "pct",
        (
            r"Blended Rate Now {v}",
            r"{v} Blended Rate(?! On All)",
            r"Effective Rate with Reinvestment of Monthly Savings {v}",
            r"blended rate (?:to|is) {v}",
            r"average interest rate up to about {v}",
            r"Be Paying {v} or Be Paying",
            r"Pay {v} OR Pay",
            r"paying just {n} in interest instead of {v}",
        ),
        scale=100,
    ),
    Figure(
        "cash_available",
        "totalAvailableCashOut",
        "money",
        (
            r"~(?<!additional )Cash Available {v}",
            r"What would you do with an extra {v}",
        ),
    ),
    Figure(
        "additional_cash",
        "additionalCashAvailable",
        "money",
        (r"your goodloan = {v} estimated additional cash available",),
    ),
    Figure(
        "loan_amount",
        "newLoanAmountGoodLoan",
        "money",
        (
            r"Same loan amount, {v}",
            r"{v} original principal amount (?!OVER)",
            r"{v} Total Debt - ",
            r"{v} total debt /",
            r"{v} your goodloan =",
            r"Loan Amount {n} {v}",
        ),
    ),
    Figure(
        "closing_costs",
        "estimatedClosingCost",
        "money",
        (r"Estimated Closing Cost - {v}",),
    ),
    Figure(
        "fha_monthly_mip",
        "fhaMonthlyMip",
        "money",
        (r"{v} × FHA MONTHLY MI", r"FHA MONTHLY MI {v}"),
    ),
    Figure("fha_ufmip", "fhaUfmip", "money", (r"FHA UPFRONT MIP {v}",)),
    Figure("va_funding_fee", "vaFundingFee", "money", (r"VA FUNDING FEE {v}",)),
    Figure(
        "years_saved",
        "termReductionWithSavingsAppliedToRemainingTerm",
        "years",
        (
            r"Time Savings {v} Years",
            r"{v} Years × Time Savings",
            r"Time Saved {v} years",
            r"{v} YRS (?:FASTER|SOONER|Term Reduction)",
            r"debt-free {v} years sooner",
            r"pay everything off {v} years earlier",
            r"{v} yrs faster",
            r"debt-free {v} years \(years eliminated\)",
            r"{v} Years Saved",
            r"Years Eliminated - {v} Years",
            r"Payoff {v} Years \( ?{n} Months\)",
        ),
        abs=True,
    ),
    Figure(
        "goodloan_term_years",
        _months_as_years("termGoodLoanSavingsApplied"),
        "years",
        (
            r"Remaining Term GoodLoan {v} Years",
            r"YRS FASTER PAY OFF ALL DEBTS IN {v} YRS",
            r"(?<!new loan to be )debt-free in {v} years",
            r"original principal amount {v} Years of repayment",
            r"Total Debt - {v} Years of repayment",
            r"= {v} remaining term in years",
        ),
        display=lambda d: (d.get("years") or {}).get("termGoodLoanSavingsApplied"),
    ),
    Figure(
        "interest_saved",
        _diff("totalInterestToBePaid", "interestWithGoodLoanSavingsApplied"),
        "money",
        (r"Save {v} in interest \(modeled\)",),
        display="interestSavingsWithGoodLoan",
    ),
    Figure(
        # The IRRRL sheet's: the mortgage's interest only, not every debt's.
        "mortgage_interest_saved",
        _first(
            "mortgageInterestSavedWithGoodLoan",
            _diff(
                "totalInterestToBePaidOnHighestMortgage",
                "interestWithGoodLoanSavingsApplied",
            ),
        ),
        "money",
        (
            r"Total Interest Eliminated - {v}",
            r"Mortgage Interest Saved - {v}",
        ),
        display="mortgageInterestSavedWithGoodLoan",
    ),
    Figure(
        "dti_before",
        "debtToIncome",
        "pct",
        (r"DTI DTI {v}", r"{v} × DTI"),
    ),
    Figure("dti_after", "goodloanDebtToIncome", "pct", (r"DTI Goodloan {v}",)),
    Figure(
        "annual_income",
        "estimatedAnnualSalary",
        "money",
        (r"EST Annual Income {v}",),
    ),
    Figure(
        "non_mortgage_balance",
        "nonMortgageBalance",
        "money",
        (
            r"Total Non-Mortgage {v}",
            r"{v} TOTAL NON-MORTGAGE DEBT",
            r"non-mortgage debt is about {v}",
            r"including {v} outside of your mortgage",
            r"Our data shows about {v}",
            r"List non-mortgage {v}",
        ),
    ),
    Figure(
        "non_mortgage_payment",
        "totalNonMortgagePayment",
        "money",
        (r"Total Non-Mortgage {n} {v}",),
    ),
    Figure(
        "plan_non_mortgage_balance",
        "planNonMortgageBalance",
        "money",
        (
            r"paying off approximately {v}",
            r"\+ {v} non-mortgage debt in your plan",
        ),
    ),
    Figure(
        "plan_non_mortgage_payment",
        "planNonMortgagePayment",
        "money",
        (r"Amount Going Towards Consumer Debt {v}",),
    ),
    Figure(
        "plan_payoff_payment",
        "planPayoffPayment",
        "money",
        (r"currently paying about {v}",),
    ),
    Figure(
        "current_total_balance",
        "totalCurrentBalance",
        "money",
        (
            r"total balances are about {v}",
            r"{v} Total Debt Balance",
            r"Total With Mortgage {v}",
            r"You owe {v}",
            r"{v} original principal amount OVER",
            r"{v} total debt over",
        ),
    ),
)
FIGURES += (
    Figure(
        "dscr_cash_available",
        _dscr("max_cash.cash_available"),
        "money",
        (
            r"Cash out available {v}",
            r"Cash available {v} \d+% of",
            r"Cash Out GoodLoan {v}",
            r"Cash Unlocked {v}",
            r"{v} Your Cash Available",
            r"Use {n} or Use A {v} Cash Available",
            r"{v} available from the doors",
        ),
        dscr=True,
    ),
    Figure(
        "dscr_payments_now",
        _dscr("current.total_payment"),
        "money",
        (
            r"Monthly Payments Now {v}",
            r"Benefits GoodLoan Monthly payments {v}",
        ),
        dscr=True,
    ),
    Figure(
        "dscr_payments_goodloan",
        _dscr("cash_flow.total_payment"),
        "money",
        (
            r"Monthly Payments GoodLoan {v}",
            r"Benefits GoodLoan Monthly payments {n} {n} {v}",
        ),
        dscr=True,
    ),
    Figure(
        "dscr_cash_flow_now",
        _dscr("current.cash_flow"),
        "money",
        (
            r"Portfolio Cash Flow Now {v}",
            r"{v} today →",
            r"= {v} CASH FLOW TODAY",
            r"Current monthly cash flow {v}",
            r"Monthly cash flow {v} [+−-]",
        ),
        dscr=True,
    ),
    Figure(
        "dscr_cash_flow_goodloan",
        _dscr("cash_flow.cash_flow"),
        "money",
        (
            r"Portfolio Cash Flow GoodLoan {v}",
            r"today → {v} with the debt cleared",
            r"= {v} NEW CASH FLOW",
            r"Proposed monthly cash flow {v}",
            r"Monthly cash flow {n} [+−-]\$[\d,.]+ {v}",
        ),
        dscr=True,
    ),
)

FIGURES_BY_NAME = {figure.name: figure for figure in FIGURES}


# --------------------------------------------------------------------------
# Numbers
# --------------------------------------------------------------------------


def _num(value):
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def quantize(value, places):
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


@dataclass
class Printed:
    value: Decimal
    places: int
    text: str


# --------------------------------------------------------------------------
# HTML -> text
# --------------------------------------------------------------------------

SKIP_TAGS = {"script", "style", "noscript", "template", "textarea", "select", "head"}
VOID_TAGS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "source",
    "track",
    "wbr",
}
# Elements read as a surface of their own and left out of the page around
# them: the client page's 15-year panel prices a different loan.
REGIONS = {"fifteenYearOption": "fifteen_year"}


class _Text(HTMLParser):
    """Visible text, one chunk per element; data-figure hooks; regions."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hooks = []  # (figure, text inside the hooked element)
        self.regions = {}  # region name -> parts
        self._skip = 0
        self._hook_stack = []  # [tag, figure, start index in parts, depth]
        self._region = None  # [name, depth]

    def _out(self):
        return self.regions[self._region[0]] if self._region else self.parts

    def handle_starttag(self, tag, attrs):
        if tag in SKIP_TAGS:
            self._skip += 1
            return
        if tag in VOID_TAGS:
            self._out().append(" ")
            return
        attrs = dict(attrs)
        if self._region:
            self._region[1] += 1
        elif attrs.get("id") in REGIONS:
            self._region = [REGIONS[attrs["id"]], 1]
            self.regions[self._region[0]] = []
        out = self._out()
        if "data-figure" in attrs:
            self._hook_stack.append([tag, attrs["data-figure"], out, len(out), 0])
        for frame in self._hook_stack:
            if frame[0] == tag:
                frame[4] += 1
        out.append(" ")

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if tag in VOID_TAGS:
            return
        out = self._out()
        out.append(" ")
        for frame in reversed(self._hook_stack):
            if frame[0] == tag:
                frame[4] -= 1
                if frame[4] == 0:
                    self._hook_stack.remove(frame)
                    self.hooks.append((frame[1], "".join(frame[2][frame[3] :])))
                break
        if self._region:
            self._region[1] -= 1
            if self._region[1] == 0:
                self._region = None

    def handle_data(self, data):
        if not self._skip:
            self._out().append(data)


def _squash(parts):
    return re.sub(r"\s+", " ", "".join(parts))


def visible_text(html):
    """(text, hooks, {region: text})"""
    parser = _Text()
    parser.feed(html)
    regions = {name: _squash(parts) for name, parts in parser.regions.items()}
    return _squash(parser.parts), parser.hooks, regions


# --------------------------------------------------------------------------
# Rendering every surface through its real view
# --------------------------------------------------------------------------


class _Session(SessionBase):
    """An in-memory session: nothing is written."""

    def load(self):
        return {}

    def exists(self, session_key):
        return False

    def create(self):
        pass

    def save(self, must_create=False):
        pass

    def delete(self, session_key=None):
        pass


def _rep():
    # Unsaved: the views read names off request.user, nothing more.
    return get_user_model()(
        username="parity-check", first_name="Parity", last_name="Check"
    )


def _request(path="/"):
    request = RequestFactory().get(path)
    request.user = _rep()
    request.session = _Session()
    request._messages = FallbackStorage(request)
    return request


def _view(name):
    from sales_app import views

    # Past login_required / require_not_purchase_client: this is a read-only
    # check run by staff, and the purchase gate is a 403 page, not a figure.
    return inspect.unwrap(getattr(views, name))


def _html(response):
    if getattr(response, "status_code", 200) != 200:
        raise Refused(f"HTTP {response.status_code}")
    return response.content.decode("utf-8", "replace")


class Refused(Exception):
    """The surface declined to render for this client (409 page, 404...)."""


def _render_with_refusals(name):
    def render(user_id):
        try:
            return _html(_view(name)(_request(), user_id))
        except Http404 as exc:
            raise Refused("404") from exc
        except Exception as exc:  # IRRRL not offered / quote unavailable pages
            if type(exc).__name__ in REFUSAL_EXCEPTIONS:
                raise Refused(type(exc).__name__) from exc
            raise

    return render


REFUSAL_EXCEPTIONS = {
    "IrrrlNotOffered",
    "QuoteUnavailable",
    "InputsMissing",
    "PermissionDenied",
}


def _client_list_row(user_id):
    """The sorted client list's row: the stored cached_monthly_savings, else
    the live figure, through the list's own annotate step."""
    from sales_app import views

    page = SimpleNamespace(object_list=[SimpleNamespace(user_id=user_id)])
    request = _request("/?sort=savings_desc")
    with patch.object(views, "_get_active_sorts", return_value=["savings"]):
        views._ensure_page_sort_annotated(page, request)
    if not page.object_list:
        raise Refused("not in the list")
    row = render_to_string(
        "user_table_row_sort.html", {"user": page.object_list[0]}, request=request
    )
    # The row has no labels, only columns (user_list.html's header): label the
    # two money columns so the reader can find them.
    cells = [
        visible_text(cell)[0].strip()
        for cell in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
    ]
    return (
        f"<p>List savings {cells[4]}</p><p>List non-mortgage {cells[8]}</p>"
        if len(cells) > 8
        else row
    )


def _mailer_row(user_id):
    """prep_bonzo's CSV row. Raw engine values, not printed text: returned as
    a dict and compared at the engine's own precision."""
    from sales_app.management.commands import prep_bonzo

    row = prep_bonzo.process_one_user(str(user_id))
    if row is None:
        raise Refused("not exported")
    prefix = "calculated_data_calculatedData_"
    return {k[len(prefix) :]: v for k, v in row.items() if k.startswith(prefix)}


# name -> (renderer, which levels it applies to: None = every level but DSCR's
# own surfaces, or a set of levels)
SURFACES = {
    "portal": (_render_with_refusals("user_detail"), None),
    "soft_pull": (_render_with_refusals("soft_pull_view"), None),
    "client_list": (_client_list_row, None),
    "book": (_render_with_refusals("generate_pdf_book"), None),
    "short_book": (_render_with_refusals("generate_pdf_short_book"), None),
    "customer_pdf": (_render_with_refusals("generate_pdf"), None),
    "one_pagers": (_render_with_refusals("generate_one_pagers"), None),
    "rebuttals": (_render_with_refusals("generate_rebuttals"), None),
    "second_letter": (_render_with_refusals("generate_second_letter"), None),
    "third_letter": (_render_with_refusals("generate_third_letter"), None),
    "fourth_letter": (_render_with_refusals("generate_fourth_letter"), None),
    "fifth_letter": (_render_with_refusals("generate_fifth_letter"), None),
    "first_envelope": (_render_with_refusals("generate_first_envelope"), None),
    "second_envelope": (_render_with_refusals("generate_second_envelope"), None),
    "third_envelope": (_render_with_refusals("generate_third_envelope"), None),
    "fourth_envelope": (_render_with_refusals("generate_fourth_envelope"), None),
    "fifth_envelope": (_render_with_refusals("generate_fifth_envelope"), None),
    "spread_big": (_render_with_refusals("generate_pdf_spread_big"), None),
    "spread_small": (_render_with_refusals("generate_pdf_spread_small"), None),
    "image_spread": (_render_with_refusals("generate_image_spread"), None),
    "email": (_render_with_refusals("generate_email_view"), None),
    "book_email": (_render_with_refusals("generate_book_email_view"), None),
    "mailer_row": (_mailer_row, None),
    "dscr_book": (_render_with_refusals("generate_pdf_dscr_book"), {5}),
    "dscr_dashboard": (_render_with_refusals("dscr_dashboard_view"), {5}),
}


def _no_network(*_args, **_kwargs):
    import requests

    raise requests.exceptions.ConnectionError("surface parity check: no network")


class SurfaceError(Refused):
    """The surface crashed (a 500 a rep would see). Reported, not raised, by
    the management command."""


@contextmanager
def read_only():
    """Every write the views make is rolled back, and no vendor is called.

    user_detail pulls the title record on GET (a paid vendor call); the
    checker reads what is stored instead.
    """
    from sales_app import views

    aliases = [alias for alias in ("default", "for_auth") if alias in connections]
    with ExitStack() as stack:
        for alias in aliases:
            stack.enter_context(transaction.atomic(using=alias))
        stack.enter_context(
            patch.object(views, "_pull_title_record", return_value=None)
        )
        # No vendor is called from a check, whatever path a view takes: every
        # HTTP request fails as an outage, which the views already handle.
        stack.enter_context(
            patch("requests.sessions.Session.request", side_effect=_no_network)
        )
        yield
        for alias in aliases:
            transaction.set_rollback(True, using=alias)


def render_all(user_id, level, surfaces=None, record_errors=False):
    """{surface: html | dict | Refused | SurfaceError}"""
    out = {}
    for name, (render, levels) in SURFACES.items():
        if surfaces and name not in surfaces:
            continue
        if levels is not None and level not in levels:
            continue
        try:
            with transaction.atomic():  # a crash must not poison the next surface
                out[name] = render(user_id)
        except Refused as exc:
            out[name] = exc
        except Exception as exc:
            if not record_errors:
                raise
            # Where it broke, not what it said: the message can carry client data.
            frame = traceback.extract_tb(exc.__traceback__)[-1]
            where = f"{Path(frame.filename).name}:{frame.lineno}"
            out[name] = SurfaceError(f"{type(exc).__name__} at {where}")
    return out


# --------------------------------------------------------------------------
# Reading the figures back out, and comparing
# --------------------------------------------------------------------------

_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_KIND = {
    # A minus sign is the figure's only when it touches it ("$-1,203",
    # "-$1,203"): "- $2,833 GOODLOAN PAYMENT" is the equation's operator.
    "money": rf"(?:[-−](?=\$))?\$\s?-?(?:{_NUM})(?:\s?[KkMm]\b)?",
    "pct": rf"(?<![\w.])[-−]?(?:{_NUM})\s?%",
    "years": rf"(?<![\w.$,])[-−]?(?:{_NUM})(?![\d,%])",
}
_ANY = rf"[+]?(?:[-−](?=\$))?\$?\s?-?(?:{_NUM})(?:\s?%|\s?[KkMm]\b)?"
_VALUE = re.compile(
    rf"(?P<neg>[-−](?=\$|\d))?\$?\s?(?P<neg2>-)?(?P<num>{_NUM})\s?(?P<suffix>%|[KkMm]\b)?"
)


def _compile(pattern, kind):
    return re.compile(
        pattern.replace("{v}", f"(?P<v>{_KIND[kind]})").replace("{n}", _ANY),
        re.IGNORECASE,
    )


_PATTERNS = [
    (figure, _compile(label.lstrip("~"), figure.kind), label.startswith("~"), label)
    for figure in FIGURES
    for label in figure.labels
]


def parse_printed(text):
    match = _VALUE.search(text)
    raw = match.group("num")
    places = len(raw.split(".")[1]) if "." in raw else 0
    value = Decimal(raw.replace(",", ""))
    suffix = (match.group("suffix") or "").lower()
    if suffix == "k":
        value, places = value * 1000, places - 3
    elif suffix == "m":
        value, places = value * 1_000_000, places - 6
    if match.group("neg") or match.group("neg2"):
        value = -value
    return Printed(value, places, text.strip())


def _display_value(figure, display):
    """The figure as round-once's display layer rounded it, or None.

    Display rates are already percents ("6.750"), dollars whole, years whole;
    sums and differences are built from rounded terms (years saved = current
    years - GoodLoan years), so this is what a surface should print.
    """
    if not display or figure.dscr:
        return None
    spec = figure.display if figure.display is not None else figure.key
    if callable(spec):
        value = spec(display)
    elif isinstance(spec, str):
        value = display.get(spec)
    else:
        return None
    if isinstance(value, str):
        value = value.strip().rstrip("%")
    return _num(value)


def expected_value(figure, calc):
    """The display value when the engine ships one (round-once), else the
    raw value in the printed unit, which compare() rounds to the surface's
    precision."""
    shown = _display_value(figure, calc.get("_display"))
    if shown is not None:
        return shown
    return raw_expected(figure, calc)


def mailer_expected(figure, calc):
    """The raw engine figure in the printed unit (the export is unrounded).
    The effective rate's raw fraction, when the engine has one (round-once)."""
    if figure.mailer_scale and calc.get(figure.key + "Raw") is not None:
        return _num(calc[figure.key + "Raw"]) * figure.mailer_scale
    return raw_expected(figure, calc)


def formatted_strings(row):
    """Mailer columns holding a formatted figure ("2.5%", "$1,234", "1,234")
    rather than a number. Round-once exports numbers only."""
    return sorted(
        key
        for key, value in row.items()
        if isinstance(value, str)
        and re.fullmatch(r"\s*[-$]?\$?[\d,]+(?:\.\d+)?\s*%?\s*", value)
        and ("%" in value or "$" in value or "," in value)
    )


def raw_expected(figure, calc):
    raw = figure.key(calc) if callable(figure.key) else calc.get(figure.key)
    if isinstance(raw, str):
        raw = raw.strip().rstrip("%")
    value = _num(raw)
    if value is None:
        return None
    return value * figure.scale


@dataclass
class Finding:
    """One printed occurrence of a figure, and what the engine says."""

    surface: str
    figure: str
    printed: str
    expected: object  # Decimal | None
    ok: bool
    rounding_only: bool = False
    context: str = ""
    label: str = ""  # the FIGURES pattern that read it, or "data-figure"

    @property
    def classification(self):
        if self.ok:
            return "ok"
        return "rounding-only" if self.rounding_only else "real"


def compare(surface, figure, printed, expected, context="", label=""):
    if expected is None:
        return Finding(
            surface, figure.name, printed.text, None, False, False, context, label
        )
    value = printed.value
    if figure.abs:
        value, expected = abs(value), abs(expected)
    places = printed.places
    if quantize(expected, places) == value:
        return Finding(
            surface,
            figure.name,
            printed.text,
            expected,
            True,
            context=context,
            label=label,
        )
    unit = Decimal(1).scaleb(-places)
    diff = abs(value - expected)
    # Rounding-only: within one printed unit of the exact figure (a floor
    # instead of a round, a ".00" on a whole number), or within 0.1% (template
    # arithmetic on already-rounded parts: $891 x 12 for $890.76 x 12).
    rounding = diff <= unit or (expected and diff / abs(expected) <= Decimal("0.001"))
    return Finding(
        surface,
        figure.name,
        printed.text,
        expected,
        False,
        bool(rounding),
        context,
        label,
    )


def read_figures(text, hooks=(), is_dscr=False):
    """[(figure, Printed, context, label)] for every labelled occurrence."""
    found = []
    for name, inner in hooks:
        figure = FIGURES_BY_NAME.get(name)
        if figure is not None and _VALUE.search(inner):
            found.append(
                (figure, parse_printed(inner), f"data-figure={name}", "data-figure")
            )
    hooked = {name for name, _ in hooks}
    for figure, pattern, not_for_dscr, label in _PATTERNS:
        if figure.name in hooked:
            continue  # a hook is the template's own word for it
        if (figure.dscr and not is_dscr) or (not_for_dscr and is_dscr):
            continue
        for match in pattern.finditer(text):
            start = max(0, match.start() - 40)
            found.append(
                (
                    figure,
                    parse_printed(match.group("v")),
                    text[start : match.end() + 20],
                    label,
                )
            )
    return found


def check_surface(surface, rendered, calc, is_dscr=False):
    """[Finding] for one rendered surface."""
    if isinstance(rendered, dict):  # the mailer row: raw engine values
        findings = []
        for figure in FIGURES:
            if callable(figure.key) or figure.key not in rendered:
                continue
            value = rendered[figure.key]
            if isinstance(value, str) and value.strip().endswith("%"):
                number = _num(value.strip().rstrip("%"))  # formatted: "1.93%"
            else:
                number = _num(value)
                if number is not None:
                    number *= figure.mailer_scale or figure.scale
            if number is None:
                continue
            # Raw floats, not text: equal to the engine's to the cent.
            printed = Printed(quantize(number, 2), 2, str(value))
            findings.append(
                compare(surface, figure, printed, mailer_expected(figure, calc))
            )
        return findings
    text, hooks, _regions = visible_text(rendered)
    return [
        compare(surface, figure, printed, expected_value(figure, calc), context, label)
        for figure, printed, context, label in read_figures(text, hooks, is_dscr)
    ]


def engine_calc(user_id):
    from sales_app import views
    from sales_app.client_types import is_dscr_level

    context = views.get_user_financial_data(user_id)
    level = getattr(context.get("financial_status"), "level", None)
    calc = dict((context.get("calculated_data") or {}).get("calculatedData") or {})
    # Round-once (sales_app/figures.py): the display layer every template
    # prints from. Absent before that branch lands.
    calc["_display"] = (context.get("calculated_data") or {}).get("display")
    if is_dscr_level(level):
        # The DSCR dashboard's own builder: the portfolio figures of record.
        dashboard = views._dscr_dashboard_context(_request(), user_id)
        calc["_dscr"] = (dashboard.get("dscr") or {}).get("projection")
    return level, calc


def check_client(user_id, surfaces=None, record_errors=False):
    """(level, {surface: [Finding] | Refused}) for one client, read-only."""
    with read_only():
        level, calc = engine_calc(user_id)
        rendered = render_all(user_id, level, surfaces, record_errors)
    results = {}
    for surface, html in rendered.items():
        if isinstance(html, Refused):
            results[surface] = html
            continue
        is_dscr = "_dscr" in calc
        results[surface] = check_surface(surface, html, calc, is_dscr)
        if isinstance(html, str):
            for region, text in visible_text(html)[2].items():
                results[region] = [
                    compare(
                        region,
                        figure,
                        printed,
                        expected_value(figure, calc),
                        ctx,
                        label,
                    )
                    for figure, printed, ctx, label in read_figures(text, (), is_dscr)
                ]
    return level, results


# --------------------------------------------------------------------------
# The data-figure hook plan: where each figure is printed, by template line
# --------------------------------------------------------------------------

# The template each surface renders (its includes are followed).
SURFACE_TEMPLATES = {
    "portal": ["user_detail.html"],
    "fifteen_year": ["partials/fifteen_year_option.html"],
    "soft_pull": ["soft_pull.html"],
    "client_list": ["user_table_row_sort.html"],
    "book": ["pdf_book.html"],
    "short_book": ["pdf_short_book.html"],
    "customer_pdf": ["pdf.component.html", "pdf_irrrl.html"],
    "one_pagers": ["one_pagers.html"],
    "rebuttals": ["rebuttals.html"],
    "second_letter": ["second_letter.html"],
    "third_letter": ["third_letter.html"],
    "fourth_letter": ["fourth_letter.html"],
    "fifth_letter": ["fifth_letter.html"],
    "first_envelope": ["first_envelope.html"],
    "second_envelope": ["second_envelope.html"],
    "third_envelope": ["third_envelope.html"],
    "fourth_envelope": ["fourth_envelope.html"],
    "fifth_envelope": ["fifth_envelope.html"],
    "spread_big": ["pdf_spread_big.html"],
    "spread_small": ["pdf_spread_small.html"],
    "image_spread": ["image_spread.html"],
    "email": ["email_template.html"],
    "book_email": ["book_email_template.html"],
    "dscr_book": ["pdf_dscr_book.html"],
    "dscr_dashboard": ["dscr_dashboard.html"],
}

_INCLUDE = re.compile(r"""{%\s*(?:include|extends)\s+["']([^"']+)["']""")


def _template_dir():
    from django.conf import settings

    return Path(settings.BASE_DIR, "templates")


def template_files(names):
    """The templates `names` render, includes followed, relative paths."""
    root, seen, todo = _template_dir(), [], list(names)
    while todo:
        name = todo.pop(0)
        if name in seen or not (root / name).is_file():
            continue
        seen.append(name)
        todo.extend(_INCLUDE.findall((root / name).read_text()))
    return seen


def _label_words(label):
    """The longest literal run of copy in a FIGURES pattern."""
    plain = re.sub(
        r"\{[vn]\}|\(\?<?[!=][^)]*\)|\\[sdwbS]|[\\^$|?*+()\[\]{}.~]", "\0", label
    )
    runs = [r.strip(" .,:;=-") for r in plain.split("\0")]
    runs = [r for r in runs if re.search(r"[A-Za-z]{3}", r)]
    return max(runs, key=len) if runs else None


def locate(surface, label):
    """["templates/x.html:LINE"] where `label`'s copy is written."""
    words = _label_words(label)
    if not words:
        return []
    needle = re.compile(re.escape(words).replace("\\ ", r"\s+"), re.IGNORECASE)
    hits = []
    for name in template_files(SURFACE_TEMPLATES.get(surface, [])):
        for number, line in enumerate(
            (_template_dir() / name).read_text().splitlines(), 1
        ):
            if needle.search(line):
                hits.append(f"templates/{name}:{number}")
    return hits


def hook_plan(findings):
    """{template: {figure: {engine_key, lines, labels}}} for every figure a
    surface printed with no data-figure hook."""
    plan = {}
    for finding in findings:
        if finding.label in ("", "data-figure") or finding.surface == "mailer_row":
            continue
        figure = FIGURES_BY_NAME[finding.figure]
        for hit in locate(finding.surface, finding.label) or [
            f"templates/{(SURFACE_TEMPLATES.get(finding.surface) or ['?'])[0]}:?"
        ]:
            path, line = hit.rsplit(":", 1)
            entry = plan.setdefault(path, {}).setdefault(
                figure.name,
                {
                    "engine_key": (
                        figure.key if isinstance(figure.key, str) else "derived"
                    ),
                    "lines": [],
                    "labels": [],
                },
            )
            if line != "?" and int(line) not in entry["lines"]:
                entry["lines"].append(int(line))
            if finding.label not in entry["labels"]:
                entry["labels"].append(finding.label)
    for figures in plan.values():
        for entry in figures.values():
            entry["lines"].sort()
    return dict(sorted(plan.items()))
