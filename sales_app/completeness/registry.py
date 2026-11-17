"""Every profile field the census tracks, as data.

The report, the per-user gap CSV and the fetch targeting all derive from this
one list, so "missing" has a single definition. Adding an entry is the only
action needed to start tracking a field; a field absent from this list is
invisible to the report and unfillable by the backfill.

Only fields the profile RENDERS belong here. A blank column nobody displays is
not a gap.

deed_path is the dotted path into a RealEstateAPI PropertyDetail payload that
could fill the field, or None. The path is relative to payload["data"], not
the raw response -- PropertyRecord.payload wraps the vendor response in a
top-level "data" key (see test_property_models.py), so a consumer must
descend into payload["data"] before walking a deed_path. Set deed_path only
for paths confirmed against a real recorded payload -- a guessed path
promises coverage the vendor never returns.
"""

from dataclasses import dataclass
from typing import Callable, Optional

from sales_app.completeness.status import (
    Status,
    date_string_status,
    money_status,
    months_status,
    rate_status,
    text_status,
)

GROUPS = ("Identity", "Property", "Mortgage", "Debts", "Derived")

# Every value field.source takes across FIELDS below.
SOURCES = ("bureau", "users", "computed")


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    group: str
    source: str  # bureau | users | computed
    status: Callable  # (user, financial_status) -> Status
    column: Optional[str] = None
    # Dotted path into payload["data"] of a RealEstateAPI PropertyDetail
    # response -- see the module docstring for why the root is "data" and
    # not the raw payload. None until confirmed against a real payload.
    deed_path: Optional[str] = None


def _user_text(column):
    def check(user, financial_status):
        return text_status(getattr(user, column))

    return check


def _fs_text(column):
    def check(user, financial_status):
        if financial_status is None:
            return Status.MISSING
        return text_status(getattr(financial_status, column))

    return check


def _fs_money(column, zero_is_real=False):
    def check(user, financial_status):
        if financial_status is None:
            return Status.MISSING
        return money_status(
            getattr(financial_status, column), zero_is_real=zero_is_real
        )

    return check


def _fs_rate(column):
    def check(user, financial_status):
        if financial_status is None:
            return Status.MISSING
        return rate_status(getattr(financial_status, column))

    return check


def _fs_date(column):
    def check(user, financial_status):
        if financial_status is None:
            return Status.MISSING
        return date_string_status(getattr(financial_status, column))

    return check


def _fs_count(column):
    def check(user, financial_status):
        if financial_status is None:
            return Status.MISSING
        return months_status(getattr(financial_status, column))

    return check


# NOTE: every deed_path below is CONFIRMED against the payloads recorded
# 2026-08-18 and kept as fixtures under sales_app/tests/fixtures/. A path stays
# None until a recorded payload proves it exists -- a wrong path reports as
# "the vendor has no data", which is indistinguishable from genuine poor
# coverage and would be acted on as if it were true.
#
# Two fields the deed can ALMOST fill, deliberately left None:
#   mortgage.rate  -- has a deed_path, but the vendor left interestRate null on
#     every property recorded so far. Kept because the path is real; the probe
#     measures whether it is ever populated.
#   debts.heloc    -- the deed records the credit LINE set at origination, not
#     the balance owed. Filling a balance gap with a limit would manufacture
#     the confidently-wrong figure this ticket exists to remove. The line is
#     stored separately as PropertyRecord.heloc_amount, display only.
# fmt: off
FIELDS = (
    # --- Identity -------------------------------------------------------
    Field("identity.first_name",   "First name",           "Identity", "users",    _user_text("first_name"),   column="first_name"),
    Field("identity.last_name",    "Last name",             "Identity", "users",    _user_text("last_name"),    column="last_name"),
    Field("identity.email",        "Email",                 "Identity", "users",    _user_text("email"),        column="email"),
    Field("identity.phone",        "Phone number",          "Identity", "users",    _user_text("phone_number"), column="phone_number"),
    Field("identity.address",      "Street address",        "Identity", "users",    _user_text("address"),      column="address"),
    Field("identity.city",         "City",                  "Identity", "users",    _user_text("city"),         column="city"),
    Field("identity.state",        "State",                 "Identity", "users",    _user_text("state"),        column="state"),
    Field("identity.zip",          "ZIP code",               "Identity", "users",    _user_text("zip_code"),     column="zip_code"),
    Field("identity.spouse",       "Co-borrower name",      "Identity", "bureau",   _fs_text("wife_husband_names"), column="wife_husband_names"),
    # --- Property -------------------------------------------------------
    Field("property.market_value",   "Home market value",   "Property", "bureau",   _fs_money("home_market_value"),               column="home_market_value"),
    Field("property.purchase_price", "Purchase price",      "Property", "bureau",   _fs_money("purchase_price"),                  column="purchase_price"),
    Field("property.purchase_date",  "Purchase date",       "Property", "bureau",   _fs_date("purchase_date"),                    column="purchase_date"),
    Field("property.taxes",          "Property taxes",      "Property", "bureau",   _fs_money("property_taxes"),                  column="property_taxes"),
    Field("property.insurance",      "Homeowners insurance", "Property", "bureau",  _fs_money("homeowners_insurance_annual"),     column="homeowners_insurance_annual"),
    # --- Mortgage -------------------------------------------------------
    Field("mortgage.lender",          "Lender",              "Mortgage", "bureau",  _fs_text("lender"),                    column="lender",                deed_path="currentMortgages.0.lenderName"),  # CONFIRMED
    Field("mortgage.rate",            "Mortgage rate",       "Mortgage", "bureau",  _fs_rate("mortgage_current_rate"),     column="mortgage_current_rate", deed_path="currentMortgages.0.interestRate"),  # CONFIRMED
    Field("mortgage.balance",         "Total mortgage debt (all properties)", "Mortgage", "bureau",  _fs_money("mortgage_overall_balance"), column="mortgage_overall_balance"),  # SUM over every mortgage tradeline -- NOT the lien on the subject home, which is mortgage_highest_balance
    Field("mortgage.payment",         "Mortgage payment",    "Mortgage", "bureau",  _fs_money("mortgage_monthly_payment"), column="mortgage_monthly_payment"),
    Field("mortgage.original_amount", "Original loan amount", "Mortgage", "bureau", _fs_money("original_loan_amount"),     column="original_loan_amount",  deed_path="currentMortgages.0.amount"),  # CONFIRMED
    Field("mortgage.original_date",   "Original loan date",  "Mortgage", "bureau",  _fs_date("original_loan_date"),        column="original_loan_date",    deed_path="currentMortgages.0.documentDate"),  # CONFIRMED 2026-08-18: signing, not recording
    Field("mortgage.term",            "Mortgage term",       "Mortgage", "bureau",  _fs_count("mortgage_term_length"),     column="mortgage_term_length",  deed_path="currentMortgages.0.term"),  # CONFIRMED
    # --- Debts ----------------------------------------------------------
    Field("debts.revolving",   "Revolving debt",      "Debts", "bureau", _fs_money("resolving_debt", zero_is_real=True),          column="resolving_debt"),
    Field("debts.installment", "Installment debt",    "Debts", "bureau", _fs_money("installment_debt", zero_is_real=True),        column="installment_debt"),
    Field("debts.auto",        "Auto loan balance",   "Debts", "bureau", _fs_money("auto_loan_total_balance", zero_is_real=True), column="auto_loan_total_balance"),
    Field("debts.student",     "Student loan balance", "Debts", "bureau", _fs_money("student_loan_balance", zero_is_real=True),    column="student_loan_balance"),
    Field("debts.heloc",       "HELOC balance",       "Debts", "bureau", _fs_money("heloc_balance", zero_is_real=True),           column="heloc_balance"),
    # --- Derived --------------------------------------------------------
    Field("derived.savings", "Cached monthly savings", "Derived", "computed", _fs_money("cached_monthly_savings", zero_is_real=True), column="cached_monthly_savings"),
)
# fmt: on

_BY_KEY = {field.key: field for field in FIELDS}


def field_by_key(key):
    """Look up one field. Raises KeyError on an unknown key, by design."""
    return _BY_KEY[key]


def deed_fillable_fields():
    """Fields with a deed_path confirmed against a real PropertyDetail payload.

    These are the only fields the backfill can write a vendor value into.
    """
    return [field for field in FIELDS if field.deed_path is not None]
