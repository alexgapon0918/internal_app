"""Every PropertyDetail field a credit-vs-title cross-check needs, as columns.

extract_deed() (deed.py) reads the first mortgage, the credit line and the
AVM. The same payload also carries the assessor's values, the tax year, the
raw last conveyance, the owners and occupancy, the property type, every
lien ever recorded (open and closed) and the foreclosure filings. They were
kept only inside PropertyRecord.payload, where nothing could query them.

This module turns them into PropertyRecord columns plus one PropertyLien row
per lien, so the Data Validation checklist, the profile and reports can read
them without re-parsing JSON. Pure: no database, no vendor call.

Paths were reconciled against 559 recorded PropertyDetail responses
(2026-10-14). What the payload does NOT carry, so nothing here invents it:

* An AVM range or confidence score. estimatedValue is a single number.
* A current mortgage BALANCE worth storing. estimatedMortgageBalance is the
  vendor's model, within 10% of the soft pull for only 43% of clients; it is
  deliberately not a column, so it cannot be mistaken for a balance.

Reliability measured against the soft pull (2026-10-19) that limits use:
tax bill present 94%; purchase price agrees 94%, date 82%; first-lien
original amount within 10% 18/28; origination date 15/27; loan type / VA
90%; HELOC presence precision 70% recall 73% (the amount is the LINE, not a
balance); second-lien precision 32%; term 20/28 (keep the 360 default); a
rate on about 4% of liens (never use it). A lien recorded after the vendor
file flags a refinance (precision about 0.74).
"""

from decimal import Decimal

from sales_app.completeness.deed import (
    _clean_decimal,
    _clean_int,
    _clean_text,
    _is_credit_line,
    _root_data,
    pinned_first_mortgage,
    read_path,
)
from sales_app.property_timeline.reconcile import parse_date

# Bump when extraction changes, so a backfill can find rows written by an
# older version (PropertyRecord.crossval_version).
CROSSVAL_VERSION = 1

# Closed-end subordinate liens. Low precision (unreleased paid-off seconds):
# a prompt to ask the client, never a debt.
SECOND_LIEN_CODES = ("SAS", "SDP")
SECOND_LIEN_LABELS = (
    "stand alone second",
    "subordinate",
    "down payment",
    "2nd mortgage",
)

# foreclosureInfo noticeType for a lis pendens filing. A release of one
# (OD / RL) is the opposite fact.
LIS_PENDENS_NOTICES = ("NOL",)


def _bool(value):
    return value if isinstance(value, bool) else None


def _positive_decimal(value):
    """A vendor amount, or None. Zero is this vendor's "unknown"."""
    amount = _clean_decimal(value)
    if amount is None or amount <= 0:
        return None
    return amount


def _positive_int(value):
    number = _clean_int(value)
    if number is None or number <= 0:
        return None
    return number


def _date(value):
    return parse_date(value) if value not in (None, "") else None


def loan_kind(entry):
    """ "VA", "FHA" or "" for one lien entry, code first, label second."""
    code = (_clean_text(entry.get("loanTypeCode")) or "").upper()
    label = (_clean_text(entry.get("loanType")) or "").lower()
    if code == "VA" or label == "va":
        return "VA"
    if code == "FHA" or label == "fha":
        return "FHA"
    return ""


def is_second_lien(entry):
    """A closed-end subordinate lien: labelled one, or recorded behind a first."""
    if _is_credit_line(entry):
        return False
    code = (_clean_text(entry.get("loanTypeCode")) or "").upper()
    label = (_clean_text(entry.get("loanType")) or "").lower()
    if code in SECOND_LIEN_CODES or any(m in label for m in SECOND_LIEN_LABELS):
        return True
    return (_clean_text(entry.get("position")) or "").lower() in ("second", "third")


def _is_open(entry):
    return entry.get("open") in (True, "Y", "y", 1)


def lien_entries(payload):
    """Every lien on the property, current and historical, as vendor dicts.

    mortgageHistory carries both (with `open`); on every recorded payload its
    open entries ARE currentMortgages, by mortgageId. Only when the history
    is missing are the current mortgages used, marked open.
    """
    data = _root_data(payload)
    history = read_path(data, "mortgageHistory")
    history = (
        [e for e in history if isinstance(e, dict)] if isinstance(history, list) else []
    )
    if history:
        return history
    current = read_path(data, "currentMortgages")
    current = (
        [e for e in current if isinstance(e, dict)] if isinstance(current, list) else []
    )
    return [dict(entry, open=True) for entry in current]


def extract_liens(payload):
    """One dict per lien, keyed by PropertyLien's field names."""
    rows = []
    for entry in lien_entries(payload):
        rate = _clean_decimal(entry.get("interestRate"))
        if rate is not None and not (Decimal("0") < rate < Decimal("100")):
            rate = None
        rows.append(
            {
                "mortgage_id": (_clean_text(entry.get("mortgageId")) or "")[:32],
                "seq_no": _clean_int(entry.get("seqNo")),
                "position": (_clean_text(entry.get("position")) or None),
                "is_open": _is_open(entry),
                "amount": _positive_decimal(entry.get("amount")),
                "recording_date": _date(entry.get("recordingDate")),
                "document_date": _date(entry.get("documentDate")),
                "maturity_date": _date(entry.get("maturityDate")),
                "loan_type": (_clean_text(entry.get("loanType")) or "")[:255] or None,
                "loan_type_code": (_clean_text(entry.get("loanTypeCode")) or "")[:16]
                or None,
                "kind": loan_kind(entry),
                "is_credit_line": _is_credit_line(entry),
                "is_second_lien": is_second_lien(entry),
                "lender_name": (_clean_text(entry.get("lenderName")) or "")[:255]
                or None,
                "lender_type": _clean_text(entry.get("lenderType")),
                "term_months": _positive_int(entry.get("term")),
                "interest_rate": rate,
                "interest_rate_type": (
                    _clean_text(entry.get("interestRateType")) or ""
                )[:64]
                or None,
                "assumable": _bool(entry.get("assumable")),
            }
        )
    return rows


# Every PropertyRecord column extract_crossval() writes. Listed once so the
# store, the backfill and the tests agree on the set.
CROSSVAL_COLUMNS = (
    "assessed_value",
    "assessed_land_value",
    "assessed_improvement_value",
    "assessment_year",
    "market_value",
    "market_land_value",
    "market_improvement_value",
    "tax_amount",
    "tax_year",
    "tax_delinquent_year",
    "last_sale_price",
    "last_sale_date",
    "last_sale_document_type",
    "last_sale_arms_length",
    "last_sale_buyer_names",
    "owner1_name",
    "owner2_name",
    "owner_type",
    "owner_occupied",
    "absentee_owner",
    "ownership_length_months",
    "property_type",
    "property_use",
    "units_count",
    "year_built",
    "living_square_feet",
    "free_and_clear",
    "open_lien_count",
    "open_mortgage_count",
    "open_heloc_count",
    "open_heloc_line_total",
    "open_second_lien_count",
    "first_lien_is_va",
    "any_open_va_lien",
    "latest_lien_recording_date",
    "pre_foreclosure",
    "lis_pendens",
    "foreclosure_notice_type",
    "latest_foreclosure_document",
    "latest_foreclosure_date",
    "foreclosure_event_count",
    "vendor_last_update",
    "crossval_version",
)


def extract_crossval(payload):
    """The cross-validation columns for one payload. Every key, always.

    Same contract as extract_deed(): a key that resolved to nothing is None,
    never missing, so "not attempted" cannot be mistaken for "no value". A
    payload without a usable data block (not found, error) yields all None
    except crossval_version, which records that extraction ran.
    """
    data = _root_data(payload)
    result = dict.fromkeys(CROSSVAL_COLUMNS)
    result["crossval_version"] = CROSSVAL_VERSION
    if not isinstance(data, dict) or not data:
        return result

    tax = data.get("taxInfo") or {}
    owner = data.get("ownerInfo") or {}
    prop = data.get("propertyInfo") or {}
    sale = data.get("lastSale") or {}

    result.update(
        {
            "assessed_value": _positive_decimal(tax.get("assessedValue")),
            "assessed_land_value": _positive_decimal(tax.get("assessedLandValue")),
            "assessed_improvement_value": _positive_decimal(
                tax.get("assessedImprovementValue")
            ),
            "assessment_year": _positive_int(tax.get("assessmentYear")),
            "market_value": _positive_decimal(tax.get("marketValue")),
            "market_land_value": _positive_decimal(tax.get("marketLandValue")),
            "market_improvement_value": _positive_decimal(
                tax.get("marketImprovementValue")
            ),
            "tax_amount": _positive_decimal(tax.get("taxAmount")),
            "tax_year": _positive_int(tax.get("year")),
            "tax_delinquent_year": _positive_int(tax.get("taxDelinquentYear")),
            "last_sale_price": _positive_decimal(sale.get("saleAmount")),
            "last_sale_date": _date(sale.get("saleDate") or sale.get("recordingDate")),
            "last_sale_document_type": (_clean_text(sale.get("documentType")) or "")[
                :128
            ]
            or None,
            "last_sale_arms_length": _bool(sale.get("armsLength")),
            "last_sale_buyer_names": (_clean_text(sale.get("buyerNames")) or "")[:255]
            or None,
            "owner1_name": (_clean_text(owner.get("owner1FullName")) or "")[:255]
            or None,
            "owner2_name": (_clean_text(owner.get("owner2FullName")) or "")[:255]
            or None,
            "owner_type": (_clean_text(owner.get("owner1Type")) or "")[:32] or None,
            "owner_occupied": _bool(
                owner.get("ownerOccupied", data.get("ownerOccupied"))
            ),
            "absentee_owner": _bool(
                owner.get("absenteeOwner", data.get("absenteeOwner"))
            ),
            "ownership_length_months": _positive_int(owner.get("ownershipLength")),
            "property_type": (_clean_text(data.get("propertyType")) or "")[:32] or None,
            "property_use": (_clean_text(prop.get("propertyUse")) or "")[:64] or None,
            "units_count": _positive_int(prop.get("unitsCount")),
            "year_built": _positive_int(prop.get("yearBuilt")),
            "living_square_feet": _positive_int(prop.get("livingSquareFeet")),
            "free_and_clear": _bool(data.get("freeClear")),
            "pre_foreclosure": _bool(data.get("preForeclosure")),
            "foreclosure_notice_type": (_clean_text(data.get("noticeType")) or "")[:16]
            or None,
            "vendor_last_update": _date(
                (_clean_text(data.get("lastUpdateDate")) or "")[:10]
            ),
        }
    )

    liens = lien_entries(payload)
    if liens:
        open_liens = [e for e in liens if _is_open(e)]
        helocs = [e for e in open_liens if _is_credit_line(e)]
        seconds = [e for e in open_liens if is_second_lien(e)]
        lines = [_positive_decimal(e.get("amount")) for e in helocs]
        lines = [line for line in lines if line is not None]
        recorded = [_date(e.get("recordingDate")) for e in liens]
        recorded = [d for d in recorded if d is not None]
        first = pinned_first_mortgage(payload)
        result.update(
            {
                "open_lien_count": len(open_liens),
                "open_mortgage_count": len(open_liens) - len(helocs),
                "open_heloc_count": len(helocs),
                "open_heloc_line_total": sum(lines) if lines else None,
                "open_second_lien_count": len(seconds),
                "first_lien_is_va": (loan_kind(first) == "VA") if first else None,
                "any_open_va_lien": any(loan_kind(e) == "VA" for e in open_liens),
                "latest_lien_recording_date": max(recorded) if recorded else None,
            }
        )

    filings = data.get("foreclosureInfo")
    filings = (
        [f for f in filings if isinstance(f, dict)] if isinstance(filings, list) else []
    )
    latest = max(
        filings,
        key=lambda f: _date(f.get("recordingDate")) or parse_date("1900-01-01"),
        default=None,
    )
    result.update(
        {
            "lis_pendens": any(
                (_clean_text(f.get("noticeType")) or "").upper() in LIS_PENDENS_NOTICES
                for f in filings
            )
            or (_clean_text(data.get("noticeType")) or "").upper()
            in LIS_PENDENS_NOTICES,
            "latest_foreclosure_document": (
                (_clean_text((latest or {}).get("documentType")) or "")[:128] or None
            ),
            "latest_foreclosure_date": _date((latest or {}).get("recordingDate")),
            "foreclosure_event_count": len(filings),
        }
    )
    return result
