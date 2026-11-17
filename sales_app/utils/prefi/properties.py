"""Preserve the Pre-Fi property grouping (EXSTNGIMPL-313).

`mapping.py` reads `Properties[]` for one purpose: flattening the loans out of
it, and only when the credit report yielded no real-estate tradelines. The
property-level fields -- Address, EstimatedValue, EstimatedEquity, OwnerNames,
PropertyType -- are read on no path at all. This module keeps them.

SCOPE: a store, nothing more. Nothing here feeds a calculation, no displayed
number moves, and the mortgage precedence in `to_soft_pull_rows` is untouched:
credit-report tradelines still replace `OpenLoans`, because the report carries
reported balances while OpenLoans balance and payment are county estimates.

Total functions, matching the rest of the Pre-Fi mapping -- a missing or
misnamed key yields None or [], never an exception. The vendor has already
been paid for the inquiry by the time any of this runs.

docs/superpowers/specs/2026-09-01-dscr-property-entry-design.md
"""

import logging
import re

from django.utils import timezone

logger = logging.getLogger(__name__)

_WHITESPACE = re.compile(r"\s+")
_PUNCTUATION = re.compile(r"[,.]+")


def normalize_address(value):
    """Uppercase, punctuation dropped, whitespace collapsed. "" for falsy.

    Punctuation goes because the two sources format differently for the same
    property: the vendor separates street from city with a NEWLINE
    ("14 Union St\\nSan Diego, CA 92101") while the client's address on file
    arrives comma-joined from `compose_client_address`
    ("14 Union St, San Diego, CA 92101"). Matching on the raw strings flags no
    primary residence at all.

    Stripping commas and periods cannot merge two genuinely different
    addresses -- they still differ by number, street or city -- so this is
    safe as the dedupe key as well as the primary-match key.

    Deliberately NOT pdf_utils.parse_street_address: that drops the street
    suffix and returns only (number, name) for filenames, discarding city,
    state and zip. Two properties at the same street number in different
    cities would collide into one.

    What this does NOT do is reconcile "St" against "Street", or "Ave"
    against "Avenue". Suffix expansion needs a real address library, and
    guessing at it would silently merge properties. A client whose file
    address is spelled with the long form simply gets no primary flag, which
    is visibly wrong rather than quietly wrong.
    """
    if not value:
        return ""
    text = _PUNCTUATION.sub(" ", str(value))
    return _WHITESPACE.sub(" ", text).strip().upper()


def compose_client_address(address, city, state, zip_code):
    """The client's four address columns as one line, for the primary match.

    `users.address` holds the STREET ALONE -- city, state and ZIP are separate
    columns -- while the vendor sends the whole thing in one field across two
    lines ("14 Union St\\nSan Diego, CA 92101"). Passing the street on its own
    compared "14 UNION ST" against "14 UNION ST SAN DIEGO CA 92101", so no
    property of any client was ever flagged primary.

    The ZIP goes through `format_zip_code` because some rows store it
    numerically and lose the leading zero, and the vendor always sends five
    digits: unpadded, an 02101 client would miss their own house. That is a
    display-side pad, which is exactly the right shape here -- nothing is
    written back, this string only ever feeds a comparison.

    Parts are joined with commas purely for readability; `normalize_address`
    strips them again. Empty parts are dropped rather than joined, so a client
    with no address on file composes to "" and flags nothing primary.
    """
    from sales_app.utils.zip_code import format_zip_code

    parts = [address, city, state, format_zip_code(zip_code)]
    return ", ".join(str(part).strip() for part in parts if part and str(part).strip())


def _number(value):
    """float, or None when the vendor did not send the field.

    Deliberately NOT `or 0`. A property with zero equity and a property whose
    equity is unknown are different facts; conflating them is what the
    provenance work exists to undo.
    """
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _loan_totals(prop):
    """(count, balance, payment) over OpenLoans[].

    Zero rather than None when the array is present and empty: no recorded
    loan is a KNOWN quantity -- the property is owned free and clear.
    """
    loans = prop.get("OpenLoans") or []
    balance = sum(_number(loan.get("EstimatedBalance")) or 0 for loan in loans)
    payment = sum(_number(loan.get("EstimatedPayment")) or 0 for loan in loans)
    return len(loans), balance, payment


def _is_name_key(key):
    """A vendor key holding a person's or entity's name: OwnerNames, and any
    Owner*/Borrower* name variant. Not OwnerOccupied, not LenderName."""
    key = str(key).lower()
    return "name" in key and ("owner" in key or "borrower" in key)


def strip_names(prop):
    """A copy of one Pre-Fi property object without owner/borrower names.

    For `raw_payload`. Deed vesting names can belong to people who are not our
    borrower (ex-spouse, parent, trust), and raw vendor bodies are not stored
    with PII. The names we need live in the `owner_names` column only.
    OpenLoans stays: it matches mortgages to properties.
    """
    out = {k: v for k, v in prop.items() if not _is_name_key(k)}
    loans = out.get("OpenLoans")
    if isinstance(loans, list):
        out["OpenLoans"] = [
            (
                {k: v for k, v in loan.items() if not _is_name_key(k)}
                if isinstance(loan, dict)
                else loan
            )
            for loan in loans
        ]
    return out


def extract_properties(data):
    """Pre-Fi response -> list of property dicts, in vendor order.

    A property with no Address is skipped: the address is the dedupe key, and
    a row that cannot be matched on a re-pull would duplicate forever.
    """
    properties = (data or {}).get("Properties") or []
    out = []
    for prop in properties:
        if not isinstance(prop, dict):
            continue
        address = prop.get("Address")
        if not address:
            logger.warning("Pre-Fi property with no Address; skipped")
            continue
        count, balance, payment = _loan_totals(prop)
        out.append(
            {
                "address": address,
                "address_normalized": normalize_address(address),
                "estimated_value": _number(prop.get("EstimatedValue")),
                "estimated_equity": _number(prop.get("EstimatedEquity")),
                "ltv": _number(prop.get("LoanToValueRatio")),
                "property_type": prop.get("PropertyType"),
                "has_hoa": prop.get("HOA"),
                "owner_names": prop.get("OwnerNames"),
                "open_loan_count": count,
                "open_loan_balance": balance,
                "open_loan_payment": payment,
                "raw_payload": strip_names(prop),
            }
        )
    return out


def persist_property_entries(data, user_id, client_address=None):
    """Write one PropertyEntry per property. Returns the number written.

    Keyed on (user_id, address_normalized), so a repeated soft pull refreshes
    a property rather than duplicating it -- the same identity discipline
    `client_token` gives soft-pull rows.

    Rows for properties the vendor no longer returns are LEFT IN PLACE. A
    property missing from one response is more likely a thin vendor result
    than a sale, and deleting a client's portfolio on a bad pull is the worse
    error. Reconciling sold properties needs its own decision.

    Rows a REP added by hand are also left alone (EXSTNGIMPL-299). The vendor
    does not know about an entity-held door someone typed in, so overwriting it
    from a pull that never contained it would silently destroy the correction
    the dashboard exists to let them make. `source` is what distinguishes the
    two, which is the other reason that column exists.
    """
    from sales_app.models import PropertyEntry

    properties = extract_properties(data)
    if not properties:
        return 0

    primary_key = normalize_address(client_address)
    written = 0
    for prop in properties:
        raw = prop.pop("raw_payload")
        normalized = prop.pop("address_normalized")
        existing = PropertyEntry.objects.filter(
            user_id=user_id, address_normalized=normalized
        ).first()
        if existing is not None and existing.source == PropertyEntry.SOURCE_MANUAL:
            continue
        PropertyEntry.objects.update_or_create(
            user_id=user_id,
            address_normalized=normalized,
            defaults={
                **prop,
                "raw_payload": raw,
                "is_primary": bool(primary_key) and normalized == primary_key,
                # Must be set explicitly: the model default only applies on
                # INSERT, so an update path that omitted it would leave a
                # stale timestamp behind.
                "fetched_at": timezone.now(),
                "source": PropertyEntry.SOURCE_PREFI,
            },
        )
        written += 1
    return written


# The vocabulary the book's disclosure #4 commits us to: rents are "verified by
# lease or Form 1007 rent schedule". `estimate` is the honest third option for a
# rep working from a market figure -- it exists so that guessing is RECORDED as
# guessing rather than dressed up as a lease, and it is what drags a derived
# DSCR to the weakest provenance.
RENT_SOURCES = ("lease", "rent_schedule", "estimate")


class InvalidRent(ValueError):
    """Rejected rent input. The message is shown to the rep."""


def clean_rent(monthly_rent, rent_source):
    """(Decimal|None, source) or raise InvalidRent.

    Blank clears BOTH fields back to unknown. A property renting for nothing
    and a property nobody has entered rent for are different facts, so a
    cleared figure must not land as 0 -- it would flow into a DSCR as though
    it had been measured.
    """
    from decimal import Decimal, InvalidOperation

    raw = "" if monthly_rent is None else str(monthly_rent).strip()
    source = (rent_source or "").strip()

    if raw == "":
        return None, ""

    try:
        value = Decimal(raw.replace(",", "").replace("$", ""))
    except (InvalidOperation, ValueError):
        raise InvalidRent("Enter the monthly rent as a number.")

    if value < 0:
        raise InvalidRent("Rent cannot be negative.")

    if source not in RENT_SOURCES:
        # Refused rather than defaulted: an unsourced figure cannot be labelled
        # for provenance, and knowing where rent came from is the entire point
        # of capturing it by hand.
        raise InvalidRent("Choose where the rent figure came from.")

    return value, source


def clean_money(raw, label):
    """Decimal or None for a rep-entered dollar amount. Blank means unknown.

    EXSTNGIMPL-299, for the per-property taxes, insurance and HOA dues that go
    into PITIA. Holds to the rule `clean_rent` set: blank clears back to
    unknown rather than landing as 0, because a tax figure nobody has looked up
    and a property genuinely exempt from tax are different facts, and only one
    of them belongs in a DSCR denominator.

    `label` names the field in the error the rep reads, so three fields sharing
    one function still produce three distinguishable messages.
    """
    from decimal import Decimal, InvalidOperation

    text = "" if raw is None else str(raw).strip()
    if text == "":
        return None

    try:
        value = Decimal(text.replace(",", "").replace("$", ""))
    except (InvalidOperation, ValueError):
        raise InvalidRent(f"Enter {label} as a number.")

    if value < 0:
        raise InvalidRent(f"{label.capitalize()} cannot be negative.")

    return value
