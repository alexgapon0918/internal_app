"""The master MISMO 3.6 lien file: the reconciled liens the ARIVE export reads.

lien_recon decides which liens are on the subject property and what each owes,
from the title and the credit file. This module gathers its inputs for one
client, maps the result to MISMO 3.6, stores it (MasterMismoFile, one row per
client, rebuilt in place) and serves it to the export (arive-proxy) over the
internal API. It is the export's source of truth for liens; the engine's own
figures (Financial Details, the quote) do not read it.

The document has two forms of the same content:

* `document`: the export's `mortgages` and `otherProperties` contract
  (arive-proxy mismoBuilder.js: name, balance, payment, lienPriority,
  mortgageType, liabilityType, helocMaximumBalanceAmount,
  securedBySubjectProperty, propertyRef; otherProperties: ref, address,
  estimatedValue, monthlyRent, maintenanceExpense, usage), plus the title lien
  behind each lien and the reconciliation's source, confidence and evidence.
* `xml`: a MISMO 3.6 DEAL fragment: the subject and each other property as
  ASSET/OWNED_PROPERTY, each lien a LIABILITY (LienPriorityType in
  EXTENSION/MISMO/TERMS_OF_LOAN, as ARIVE writes it), and an
  ASSET_IsAssociatedWith_LIABILITY arc from the property each lien is on.

Which property a lien is on follows lien_recon: the subject's title first,
then place_off_title over the client's non-primary Pre-Fi properties (their
own title when on file, then Pre-Fi OpenLoans). Only the subject's liens
count in the subject's lien totals; a lien on another property counts in
that property's, and one on no known property in none (listed in
`unassigned`, flagged with a hint for the rep).

A lien on another property carries LienPriorityType Other (not secured by the
subject) and is associated with that property only. A lien the title shows open
but the reconciliation deduced repaid goes in `released` and, in the XML, as a
$0 LIABILITY excluded from the ratios, associated with no property. Unverified
second-lien debt is listed for the rep and never written as a LIABILITY.
"""

import datetime
import re
import xml.etree.ElementTree as ET

from django.http import JsonResponse
from django.views.decorators.http import require_GET

from sales_app import lien_recon, title_check
from sales_app.models import (
    FinancialStatus,
    MasterMismoFile,
    PropertyEntry,
    SoftPullEntry,
    Users,
)
from sales_app.routing.api import _service_token_matches
from sales_app.utils.zip_code import format_zip_code

MISMO_NS = "http://www.mismo.org/residential/2009/schemas"
XLINK_NS = "http://www.w3.org/1999/xlink"
ARCROLE = "urn:fdc:mismo.org:2009:residential/"
CREDIT_FIELDS = (
    "mortgage_overall_balance",
    "mortgage_highest_balance",
    "mortgage_monthly_payment",
    "mortgage_highest_payment",
    "original_loan_amount",
    "original_loan_date",
    "second_mortgage_balance",
    "second_mortgage_monthly_payment",
)
# Title loanTypeCode -> MISMO MortgageType. Anything else is Other.
MORTGAGE_TYPE = {
    "VA": "VA",
    "FHA": "FHA",
    "COV": "Conventional",
    "CON": "Conventional",
    "G": "Conventional",
}


def _title_record(user):
    """The client's displayable title record, whatever address it is for (one per client)."""
    from sales_app import views  # views imports half the app; only this call needs it

    return views._property_record_for(user.user_id)


def _same_street(a, b):
    return title_check._street_key(a) == title_check._street_key(b)


def _address(raw):
    """A one-line or vendor two-line address as {line1, city, state, zip} (the builder's parseAddress)."""
    parts = [
        p.strip() for p in str(raw or "").replace("\n", ",").split(",") if p.strip()
    ]
    if not parts:
        return {"line1": None, "city": None, "state": None, "zip": None}
    last = parts[-1].split()
    has_zip = bool(last) and re.fullmatch(r"\d{5}(-\d{4})?", last[-1]) is not None
    return {
        "line1": ", ".join(parts[:-2]) if len(parts) > 2 else parts[0],
        "city": parts[-2] if len(parts) > 1 else None,
        "state": " ".join(last[:-1]) if has_zip else None,
        "zip": last[-1] if has_zip else None,
    }


def _open_loans(entry):
    """A Pre-Fi property's OpenLoans[], else its one stored loan."""
    loans = (entry.raw_payload or {}).get("OpenLoans")
    if loans:
        return loans
    if entry.open_loan_count == 1 and entry.open_loan_balance:
        return [{"LenderName": None, "EstimatedBalance": entry.open_loan_balance}]
    return []


def other_properties(user):
    """The client's other real estate: non-primary property entries, never the subject's address."""
    subject = title_check._street_key(user.address)
    return [
        e
        for e in PropertyEntry.objects.filter(
            user_id=user.user_id, is_primary=False
        ).order_by("id")
        if title_check._street_key(_address(e.address)["line1"]) != subject
    ]


def reconcile_client(user_id):
    """(recon, financial_status, record, as_of, source, other properties) for one client, or None without a credit file."""
    from sales_app import services

    user = Users.objects.filter(pk=user_id).first()
    fs = (
        FinancialStatus.objects.filter(user_id=user_id)
        .order_by("-created_at", "-financial_status_id")
        .first()
    )
    if user is None or fs is None:
        return None
    any_record = _title_record(user)
    # The subject's title only when it is for the address on file now (views._title_inputs' rule).
    record = (
        any_record
        if any_record is not None
        and _same_street(any_record.address_used, user.address)
        else None
    )
    payload = record.payload if record is not None else {}
    credit = {k: getattr(fs, k, None) for k in CREDIT_FIELDS}
    # The credit file's date: its last soft-pull refresh, else the bureau import.
    as_of = lien_recon._date(fs.data_as_of or fs.created_at) or datetime.date.today()
    rows = [
        {
            "category": e.category,
            "balance": e.balance_amount,
            "payment": e.payment_amount,
            "credit_limit": e.credit_limit,
            "lender": e.lender,
            # Added by the engine's soft_pull_entries.opened_year migration; absent before it.
            "opened_year": getattr(e, "opened_year", None),
        }
        for e in SoftPullEntry.objects.filter(user_id=user_id).exclude(omitted=True)
        if e.category in ("mortgage", "second_mortgage", "heloc", "revolving")
    ]
    lines = [l.amount for l in lien_recon.title_liens(payload) if l.open and l.is_line]
    home_equity = (
        services.bureau_home_equity(
            user_id,
            fs.all_balances,
            fs.mortgage_overall_balance,
            fs.resolving_debt,
            fs.installment_debt,
            fs.auto_loan_total_balance,
        )
        or 0.0
    )
    revolving_line = (
        services.heloc_in_revolving_by_payment(
            fs.resolving_debt,
            fs.resolving_debt_monthly_payment,
            max(lines, default=0.0),
            fs.bankcard_balance,
        )
        if lines
        else 0.0
    )
    real_estate_rows = [r for r in rows if r["category"] != "revolving"]
    recon = lien_recon.reconcile(
        payload,
        credit,
        as_of,
        home_equity,
        revolving_line,
        rows=rows if real_estate_rows else None,
    )
    title_lists_liens = record is not None and bool(
        lien_recon.title_as_of(lien_recon.title_liens(payload), as_of)[0]
    )
    others = other_properties(user)
    # A title on file for another property's address is that property's: its open
    # liens are matched before Pre-Fi's OpenLoans.
    other_title = lambda e: (
        lien_recon.title_as_of(lien_recon.title_liens(any_record.payload), as_of)[0]
        if record is None
        and any_record is not None
        and _same_street(any_record.address_used, _address(e.address)["line1"])
        else []
    )
    lien_recon.place_off_title(
        recon,
        [
            {
                "ref": str(e.id),
                "title_liens": other_title(e),
                "open_loans": _open_loans(e),
            }
            for e in others
        ],
        as_of,
        title_lists_liens,
    )
    source = "soft_pull" if real_estate_rows else "bureau"
    return recon, fs, record, as_of, source, others


def _money(v):
    return None if v is None else round(float(v), 2)


def _maintenance(entry):
    """Monthly taxes + insurance + HOA dues; None when none of them is on file."""
    parts = [entry.monthly_taxes, entry.monthly_insurance, entry.monthly_hoa]
    known = [float(p) for p in parts if p is not None]
    return _money(sum(known)) if known else None


def document(recon, user, fs, as_of, source, others=()):
    """The export's contract: the subject's liens, other properties and their mortgages, and the audit trail."""
    mortgages = []
    for lien in recon.liens:
        t = lien.title
        heloc = lien.role == lien_recon.HELOC
        mortgages.append(
            {
                "name": t.lender if t else lien.lender,
                "balance": _money(lien.balance),
                "payment": _money(lien.payment),
                "lienPriority": lien.priority,
                "liabilityType": "HELOC" if heloc else "MortgageLoan",
                # The line: the soft pull's limit, else the amount the title recorded.
                "helocMaximumBalanceAmount": (
                    _money(lien.credit_limit or (t.amount if t and t.is_line else None))
                    if heloc
                    else None
                ),
                "mortgageType": (
                    MORTGAGE_TYPE.get(t.code, "Other") if t and not t.is_line else None
                ),
                "securedBySubjectProperty": lien.secured_by_subject,
                "propertyRef": lien.property_ref,
                # title_may_be_stale on a subject lien no title shows; the rep re-pulls the title.
                "flag": lien.flag,
                "flagText": (
                    lien_recon.TITLE_MAY_BE_STALE
                    if lien.flag == "title_may_be_stale"
                    else lien_recon.UNASSIGNED_HINTS.get(lien.hint)
                ),
                "role": lien.role,
                "source": lien.source,
                "confidence": lien.confidence,
                "evidence": lien.evidence,
                "title": (
                    None
                    if t is None
                    else {
                        "mortgageId": t.mortgage_id,
                        "loanTypeCode": t.code,
                        "position": t.position,
                        "recordedAmount": t.amount,
                        "documentDate": t.date.isoformat() if t.date else None,
                    }
                ),
            }
        )
    unverified = [
        {
            "balance": _money(lien.balance),
            "payment": _money(lien.payment),
            "liabilityType": (
                "HELOC" if lien.role == lien_recon.HELOC else "MortgageLoan"
            ),
            "source": lien.source,
            "evidence": lien.evidence,
        }
        for lien in recon.unverified
    ]
    unassigned = [
        {
            "name": lien.lender,
            "balance": _money(lien.balance),
            "payment": _money(lien.payment),
            "flag": "unassigned_mortgage_debt",
            "hint": lien.hint,
            "hintText": lien_recon.UNASSIGNED_HINTS.get(lien.hint),
            "source": lien.source,
            "evidence": lien.evidence,
        }
        for lien in recon.liens
        if lien.role == lien_recon.OTHER and lien.property_ref is None and lien.balance
    ]
    released = [
        {
            "mortgageId": l.mortgage_id,
            "loanTypeCode": l.code,
            "recordedAmount": l.amount,
            "documentDate": l.date.isoformat() if l.date else None,
            "lender": l.lender,
            # Satisfied, release never recorded: a $0 liability on no property.
            "status": "SatisfiedReleaseNotRecorded",
            "name": l.lender,
            "balance": 0.0,
            "payment": 0.0,
            "lienPriority": lien_recon.PRIORITY.get(l.position),
            "liabilityType": "MortgageLoan",
            "mortgageType": MORTGAGE_TYPE.get(l.code, "Other"),
            "securedBySubjectProperty": False,
        }
        for l in recon.released
    ]
    return {
        "mismoVersion": "3.6",
        "asOf": as_of.isoformat(),
        "source": source,
        "subjectProperty": {
            "address": {
                "line1": user.address,
                "city": user.city,
                "state": user.state,
                "zip": format_zip_code(user.zip_code),
            },
            "estimatedValue": _money(fs.home_market_value),
        },
        "mortgages": mortgages,
        "otherProperties": [
            {
                "ref": str(e.id),
                "address": _address(e.address),
                "estimatedValue": _money(e.estimated_value),
                "monthlyRent": _money(e.monthly_rent),
                "maintenanceExpense": _maintenance(e),
                # Rent on file means it is let; otherwise a second home.
                "usage": "Investment" if e.monthly_rent is not None else "SecondHome",
            }
            for e in others
        ],
        # Mortgage debt beyond what a title listing liens shows, on no property on
        # file (Product Lead 2026-10-26): a LIABILITY on no property, never on the
        # subject's liens, CLTV or payoff, flagged for the rep with a hint.
        "unassigned": unassigned,
        "released": released,
        # Second-lien debt the title does not confirm: shown to the rep, never sent as a lien.
        "unverified": unverified,
        "flags": recon.flags,
    }


def _leaf(parent, name, value):
    if value is not None and value != "":
        ET.SubElement(parent, name).text = str(value)


def _owned_property(assets, seq, liens, address, value, subject, other=None):
    """One ASSET/OWNED_PROPERTY, children in XSD order; its lien totals are `liens` only."""
    asset = ET.SubElement(assets, "ASSET")
    asset.set("SequenceNumber", str(seq))
    asset.set("xlink:label", f"ASSET_{seq}")
    owned = ET.SubElement(asset, "OWNED_PROPERTY")
    detail = ET.SubElement(owned, "OWNED_PROPERTY_DETAIL")
    other = other or {}
    _leaf(detail, "OwnedPropertyDispositionStatusType", "Retain")
    _leaf(
        detail,
        "OwnedPropertyLienInstallmentAmount",
        _money(sum(x["payment"] or 0 for _, x in liens)),
    )
    _leaf(
        detail,
        "OwnedPropertyLienUPBAmount",
        _money(sum(x["balance"] or 0 for _, x in liens)),
    )
    _leaf(
        detail, "OwnedPropertyMaintenanceExpenseAmount", other.get("maintenanceExpense")
    )
    _leaf(detail, "OwnedPropertyRentalIncomeGrossAmount", other.get("monthlyRent"))
    _leaf(detail, "OwnedPropertySubjectIndicator", "true" if subject else "false")
    prop = ET.SubElement(owned, "PROPERTY")
    a = ET.SubElement(prop, "ADDRESS")
    _leaf(a, "AddressLineText", address["line1"])
    _leaf(a, "CityName", address["city"])
    _leaf(a, "PostalCode", address["zip"])
    _leaf(a, "StateCode", address["state"])
    _leaf(ET.SubElement(prop, "PROPERTY_DETAIL"), "PropertyEstimatedValueAmount", value)
    if other.get("usage"):
        _leaf(
            ET.SubElement(prop, "PROPERTY_USE_SUMMARY"),
            "PropertyCurrentUsageType",
            other["usage"],
        )
    return asset.get("xlink:label")


def to_xml(doc):
    """The document as a MISMO 3.6 DEAL fragment (ASSETS, LIABILITIES, RELATIONSHIPS)."""
    # Plain names and the two declarations on the root, as a MISMO file is written:
    # ElementTree's own namespace handling cannot leave SequenceNumber unqualified.
    m = lambda name, parent: ET.SubElement(parent, name)
    deal = ET.Element("DEAL", {"xmlns": MISMO_NS, "xmlns:xlink": XLINK_NS})
    # (label, lien) pairs; a property's lien totals and arcs take only its own.
    # Released liens ($0, excluded) follow the open ones; they are on no property,
    # so no asset claims them and they get no arc.
    labelled = [
        (f"LIABILITY_{i}", x)
        for i, x in enumerate(doc["mortgages"] + doc["released"], start=1)
    ]
    on = lambda keep: [(label, x) for label, x in labelled if keep(x)]
    assets = m("ASSETS", deal)
    # (asset label, liens on it): the subject first, then each other property.
    subject = on(lambda x: x["securedBySubjectProperty"])
    owners = [
        (
            _owned_property(
                assets,
                1,
                subject,
                doc["subjectProperty"]["address"],
                doc["subjectProperty"]["estimatedValue"],
                subject=True,
            ),
            subject,
        )
    ]
    for seq, p in enumerate(doc.get("otherProperties", []), start=2):
        liens = on(
            lambda x: not x["securedBySubjectProperty"]
            and x.get("propertyRef") == p["ref"]
        )
        owners.append(
            (
                _owned_property(
                    assets, seq, liens, p["address"], p["estimatedValue"], False, p
                ),
                liens,
            )
        )
    liabilities = m("LIABILITIES", deal)
    for label, x in labelled:
        node = m("LIABILITY", liabilities)
        node.set("SequenceNumber", label.split("_")[1])
        node.set("xlink:label", label)
        d = m("LIABILITY_DETAIL", node)
        if x.get("status") == "SatisfiedReleaseNotRecorded":
            _leaf(d, "LiabilityExclusionIndicator", "true")
        _leaf(d, "HELOCMaximumBalanceAmount", x.get("helocMaximumBalanceAmount"))
        _leaf(d, "LiabilityMonthlyPaymentAmount", x["payment"])
        _leaf(
            d,
            "LiabilitySecuredBySubjectPropertyIndicator",
            "true" if x["securedBySubjectProperty"] else "false",
        )
        _leaf(d, "LiabilityType", x["liabilityType"])
        _leaf(d, "LiabilityUnpaidBalanceAmount", x["balance"])
        _leaf(d, "MortgageType", x["mortgageType"])
        if x["lienPriority"]:
            terms = m("TERMS_OF_LOAN", m("MISMO", m("EXTENSION", d)))
            _leaf(terms, "LienPriorityType", x["lienPriority"])
            if x["lienPriority"] == lien_recon.NOT_SECURED:
                _leaf(
                    terms,
                    "LienPriorityTypeOtherDescription",
                    "NotSecuredBySubjectProperty",
                )
        if x["name"]:
            _leaf(m("NAME", m("LIABILITY_HOLDER", node)), "FullName", x["name"])
    arcs = [(asset, label) for asset, liens in owners for label, _ in liens]
    if arcs:
        relationships = m("RELATIONSHIPS", deal)
        for i, (asset, label) in enumerate(arcs, start=1):
            r = m("RELATIONSHIP", relationships)
            r.set("SequenceNumber", str(i))
            r.set("xlink:arcrole", f"{ARCROLE}ASSET_IsAssociatedWith_LIABILITY")
            r.set("xlink:from", asset)
            r.set("xlink:to", label)
    return ET.tostring(deal, encoding="unicode")


def build(user_id):
    """Reconcile, map and store one client's master MISMO file; None without a credit file."""
    result = reconcile_client(user_id)
    if result is None:
        return None
    recon, fs, record, as_of, source, others = result
    user = Users.objects.get(pk=user_id)
    doc = document(recon, user, fs, as_of, source, others)
    master, _ = MasterMismoFile.objects.update_or_create(
        user_id=user_id,
        defaults={
            "as_of": as_of,
            "source": source,
            "document": doc,
            "xml": to_xml(doc),
            "title_fetched_at": record.fetched_at if record is not None else None,
        },
    )
    return master


@require_GET
def master_mismo_api(request, user_id):
    """GET internal/clients/<id>/master-mismo/: rebuilt on every call, so it is never stale."""
    if not _service_token_matches(request, "MISMO_EXPORT"):
        return JsonResponse({"error": "Forbidden"}, status=403)
    master = build(user_id)
    if master is None:
        return JsonResponse({"error": "No credit file for this client"}, status=404)
    return JsonResponse(
        {"builtAt": master.built_at.isoformat(), **master.document, "xml": master.xml}
    )
