"""Read-only access to the title's cross-validation facts for one client.

The contract for anything that checks the credit file against the title
(the Data Validation checklist, reports, the profile): call title_facts()
and read plain values. No vendor call, no JSON paths, no writes.

    facts = title_facts(user_id)
    if facts and facts["usable"]:
        facts["columns"]["tax_amount"]          # Decimal or None
        facts["columns"]["first_lien_is_va"]    # True / False / None
        [lien for lien in facts["liens"] if lien["is_open"] and lien["is_credit_line"]]

`usable` is True only for a name-confirmed hit: anything else describes an
address, not this client, and must not be checked against their file.

Column meanings and the reliability that limits each one's use are on
PropertyRecord (models.py) and in completeness/crossval.py. In short: never
read a balance or a rate from here, and treat second-lien and HELOC counts as
prompts to ask, not as debts.
"""

from sales_app.completeness.crossval import CROSSVAL_COLUMNS
from sales_app.models import PropertyLien, PropertyRecord

# Deed columns that predate the cross-validation set and are still read.
DEED_COLUMNS = (
    "estimated_value",
    "lender_name",
    "loan_type",
    "loan_amount",
    "document_date",
    "recording_date",
    "maturity_date",
    "heloc_amount",
    "heloc_lender_name",
)

LIEN_FIELDS = (
    "mortgage_id",
    "position",
    "is_open",
    "amount",
    "recording_date",
    "document_date",
    "maturity_date",
    "loan_type",
    "loan_type_code",
    "kind",
    "is_credit_line",
    "is_second_lien",
    "lender_name",
    "term_months",
)


def title_facts(user_id):
    """The stored title facts for a client, or None when nothing was pulled.

    Returns {"outcome", "usable", "fetched_at", "address_used",
    "columns": {...}, "liens": [{...}, ...]}. `columns` holds every
    cross-validation column plus the deed columns; `liens` every recorded lien,
    open first, newest first. interest_rate is left out of the lien dicts on
    purpose: it must not be used (crossval.py). term_months is a cross-check
    only; the 360 default stands.
    """
    record = PropertyRecord.objects.filter(user_id=user_id).first()
    if record is None:
        return None
    columns = {name: getattr(record, name) for name in DEED_COLUMNS + CROSSVAL_COLUMNS}
    liens = list(PropertyLien.objects.filter(record=record).values(*LIEN_FIELDS))
    return {
        "outcome": record.outcome,
        "usable": record.outcome == PropertyRecord.Outcome.HIT
        and record.name_confirmed,
        "fetched_at": record.fetched_at,
        "address_used": record.address_used,
        "columns": columns,
        "liens": liens,
    }
