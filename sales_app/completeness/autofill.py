"""Fill a hand-created client's blank fields from their title record.

When a rep adds a client by hand, the only figures on file are the ones they
typed. The title record (RealEstateAPI PropertyDetail) already knows the
home value, the tax bill, the purchase and the first mortgage, and the Edit
page's "Fill blanks from title" button proved the guards for copying them.
This applies the same guards automatically, once, right after creation:

* the record must pass views._title_fill_source(): a name-confirmed hit,
  pulled within TITLE_FILL_MAX_AGE_DAYS (180), naming the client as a
  current owner;
* loan fields additionally need pinned_first_mortgage(): exactly one
  non-credit-line entry at position "First";
* the purchase needs an arm's-length conveyance that is not a foreclosure
  or trustee sale (the Step 4 is_purchase rule);
* only a BLANK field is written. A value the rep typed is never touched.

Deliberately never filled, whatever the title says (measured against the soft
pull on 2026-10-19):

* any mortgage BALANCE: the vendor's is a model, 43% within 10%;
* the interest RATE: present on about 4% of liens;
* the TERM: 20/28 agree; the 360 default the create path sets is kept;
* HELOC and second-lien figures: the recorded amount is a credit line or an
  often-unreleased lien, not a debt.

Each filled field gets a FieldProvenance row, source RECORD, timestamped with
the record's fetched_at, so the profile shows the value as public-record
sourced rather than as something the client told us.
"""

import logging
from dataclasses import dataclass, field
from decimal import Decimal

from django.db import transaction

from sales_app import provenance
from sales_app.completeness.crossval import loan_kind
from sales_app.completeness.deed import (
    _clean_decimal,
    _clean_text,
    pinned_first_mortgage,
)
from sales_app.completeness.selection import latest_financial_status
from sales_app.models import FieldProvenance
from sales_app.property_timeline.reconcile import parse_date

logger = logging.getLogger(__name__)

# Marks the FieldProvenance rows this module writes, so a later hand edit can
# remove exactly these (forget_changed) and never an exception written for
# another reason.
AUTOFILL_NOTE = "Filled from the title record when the client was created"

# financial_status column -> the financialData key FieldProvenance and
# provenance.resolve() use. The ONLY columns this module may write.
AUTOFILL_FIELDS = {
    "home_market_value": "homeMarketValue",
    "property_taxes": "propertyTaxes",
    "purchase_price": "purchasePrice",
    "purchase_date": "purchaseDate",
    "original_loan_amount": "originalLoanAmount",
    "original_loan_date": "originalLoanDate",
    "lender": "lender",
    "va_loan_date": "vaLoanDate",
}

# Never written by this module. Asserted by the tests, so adding one of these
# to AUTOFILL_FIELDS fails loudly.
NEVER_FILLED = (
    "mortgage_overall_balance",
    "mortgage_highest_balance",
    "mortgage_current_rate",
    "mortgage_term_length",
    "heloc_balance",
    "second_mortgage_balance",
    "second_mortgage_current_rate",
    "second_mortgage_term_length",
)

_LENDER_PLACEHOLDERS = {"0", "-1", "None", "N/A"}
_NOT_A_PURCHASE = ("foreclosure", "trustee")


@dataclass
class AutofillResult:
    filled: dict = field(default_factory=dict)  # column -> stored value
    skipped_reason: str = ""

    @property
    def count(self):
        return len(self.filled)


def _plain(value):
    """A positive amount as the plain text the Edit form parses, else None."""
    amount = _clean_decimal(value)
    if amount is None or amount <= 0:
        return None
    return format(Decimal(amount).normalize(), "f")


def _us_date(value):
    parsed = parse_date(value) if value not in (None, "") else None
    return parsed.strftime("%m/%d/%Y") if parsed else None


def _is_purchase(last_sale):
    """The Step 4 rule: arm's length, and not a foreclosure or trustee sale."""
    if last_sale.get("armsLength") is not True:
        return False
    kind = f"{last_sale.get('transactionType') or ''} {last_sale.get('documentType') or ''}".lower()
    return not any(word in kind for word in _NOT_A_PURCHASE)


def title_values(payload):
    """What the title offers, as Edit-form inputs, before any blank check.

    Keyed by Edit form input name (the shape extract_financial_status_data
    parses), so stored formats match a rep's own entry exactly.
    """
    data = (payload or {}).get("data") if isinstance(payload, dict) else None
    data = data or {}
    tax = data.get("taxInfo") or {}
    sale = data.get("lastSale") or {}
    values = {
        "home_market_value": _plain(data.get("estimatedValue")),
        "property_taxes": _plain(tax.get("taxAmount")),
    }
    if _is_purchase(sale):
        values["purchase_price"] = _plain(sale.get("saleAmount"))
        values["purchase_date"] = _us_date(sale.get("saleDate"))

    loan = pinned_first_mortgage(payload)
    if loan is not None:
        amount = _plain(loan.get("amount"))
        signed = _us_date(loan.get("documentDate"))
        values["original_loan_amount"] = amount
        values["original_loan_date"] = signed
        lender = (_clean_text(loan.get("lenderName")) or "").strip()
        values["lender"] = (
            lender if lender and lender not in _LENDER_PLACEHOLDERS else None
        )
        if loan_kind(loan) == "VA":
            values["va_loan_date"] = signed
    return {name: value for name, value in values.items() if value}


def _is_blank(value):
    if value is None:
        return True
    return isinstance(value, str) and not value.strip()


def autofill_from_title(user, now=None):
    """Fill this client's blank fields from their title record. Returns AutofillResult.

    Writes nothing, and says why, when the record fails a guard or the
    client has no financial_status row. Safe to call more than once: a
    field filled the first time is no longer blank the second.
    """
    # Local imports: views imports completeness modules at module scope.
    from sales_app.views import _title_fill_source, extract_financial_status_data

    record, payload, _data, reason = _title_fill_source(user, now)
    if record is None:
        return AutofillResult(skipped_reason=reason or "No usable title record.")

    financial_status = latest_financial_status(user)
    if financial_status is None:
        return AutofillResult(
            skipped_reason="The client has no financial record to fill."
        )

    offered = title_values(payload)
    parsed = extract_financial_status_data(offered)
    changes = {
        column: value
        for column, value in parsed.items()
        if column in AUTOFILL_FIELDS
        and _is_blank(getattr(financial_status, column, None))
    }
    if not changes:
        return AutofillResult(skipped_reason="No blank field the title could fill.")

    with transaction.atomic():
        for column, value in changes.items():
            setattr(financial_status, column, value)
        financial_status.save(update_fields=list(changes))
        for column in changes:
            FieldProvenance.objects.update_or_create(
                user_id=user.user_id,
                field_key=AUTOFILL_FIELDS[column],
                defaults={
                    "financial_status_id": financial_status.pk,
                    "source": provenance.RECORD.key,
                    "note": AUTOFILL_NOTE,
                    "recorded_at": record.fetched_at,
                },
            )
    return AutofillResult(filled=changes)


def snapshot(financial_status):
    """The auto-fillable columns as stored, for forget_changed()."""
    if financial_status is None:
        return {}
    return {
        column: getattr(financial_status, column, None) for column in AUTOFILL_FIELDS
    }


def forget_changed(user, financial_status, before):
    """Drop this module's provenance for any field a rep has since changed.

    The value is the rep's now, not the deed's. Only rows carrying
    AUTOFILL_NOTE are removed; an exception written for another reason stays.
    """
    if financial_status is None or not before:
        return
    changed = [
        AUTOFILL_FIELDS[column]
        for column, value in before.items()
        if getattr(financial_status, column, None) != value
    ]
    if changed:
        FieldProvenance.objects.filter(
            user_id=user.user_id, field_key__in=changed, note=AUTOFILL_NOTE
        ).delete()


def fetch_and_autofill(user, caller):
    """The create-time step: one budgeted title pull, then fill blanks.

    Returns (record, AutofillResult). Never raises: creating the client has
    already succeeded and must not be undone by a vendor or fill failure.
    Spends a call only when the profile open would have (no answer yet, or
    past the cooldown), only when the live allowance has room, and only when
    there is an address to call with -- the same rules as
    views._pull_title_record, which the profile then finds already satisfied.
    """
    from sales_app.completeness.budget import remaining_for_live
    from sales_app.models import PropertyRecord
    from sales_app.views import _needs_refresh

    record = PropertyRecord.objects.filter(user_id=user.user_id).first()
    try:
        if _needs_refresh(record) and remaining_for_live() > 0 and user.address:
            from sales_app.completeness.store import fetch_and_store

            record = fetch_and_store(user, caller=caller)
    except Exception:
        logger.exception("create: title pull failed for %s", user.user_id)
        return record, AutofillResult(skipped_reason="The title search failed.")

    try:
        return record, autofill_from_title(user)
    except Exception:
        logger.exception("create: title auto-fill failed for %s", user.user_id)
        return record, AutofillResult(skipped_reason="The title auto-fill failed.")
