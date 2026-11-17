"""Which property a mortgage-type tradeline is on: the subject home, or another.

Product rule (Salvador, 2026-10-26): a refinance of the subject home does not
pay off the mortgages on the borrower's OTHER properties (second home, rental,
investment). They stay in the borrower's debts as leftover debt, payment in the
DTI, and never count toward the subject's liens or CLTV. DSCR is the mirror
image: the DSCR loan is on the other property, so its mortgages are paid off
and nothing on the primary home is.

The credit report lists real-estate accounts flat, with nothing saying which
property each is on (prefi/mapping.py), so every mortgage, second mortgage and
HELOC trade is placed by this rule, in order. Positive evidence only
(Salvador, 2026-10-26): a trade leaves the home ONLY when another property's
record shows it.

1. TITLE   the subject's title has an open lien recorded on/before the credit
           file date that matches the trade (lender, or balance within the
           title check's band) -> SUBJECT.
2. OTHER   another property's own record -- Pre-Fi's non-primary OpenLoans
           (property_entries), or that property's title when one is stored --
           carries an open loan matching the trade (lender AND balance within
           10%) -> OTHER.
3. STALE   no usable subject title, or one with no open lien -> SUBJECT,
           flagged title_may_be_stale ("title may be stale, re-pull title").
           On the soft-pull benchmark every trade a free-and-clear title would
           have moved was the client's own mortgage (27 of 27).
4. else    SUBJECT, as before this rule, flagged unverified_property.

place() is the rule and is pure. subject_title() and other_properties() read
its inputs. The engine applies it in views.other_property_liens(); the lien
export uses the same place(). Do not copy it.
"""

import re
from dataclasses import dataclass

from sales_app.title_check import BALANCE_TOLERANCE_PCT

SUBJECT = "subject"
OTHER = "other"

BRANCH_TITLE = 1
BRANCH_OTHER_PROPERTY = 2
BRANCH_TITLE_MAY_BE_STALE = 3
BRANCH_UNVERIFIED = 4

PREFI_BALANCE_TOLERANCE = 0.10

# Words every lender name carries; the first word left is the lender.
# "WELLS FARGO HM MORTGAG" (bureau) and "Wells Fargo Bank NA" (deed) -> WELLS.
_LENDER_NOISE = frozenset(
    [
        "THE",
        "A",
        "N",
        "NA",
        "FSB",
        "BANK",
        "BK",
        "MORTGAGE",
        "MORTGAG",
        "MTG",
        "MTGE",
        "HOME",
        "HM",
        "LOAN",
        "LOANS",
        "LLC",
        "INC",
        "CORP",
        "CORPORATION",
        "CO",
        "COMPANY",
        "FINANCIAL",
        "FIN",
        "SERVICES",
        "SERVICING",
        "SVCS",
        "FEDERAL",
        "CREDIT",
        "UNION",
        "FCU",
        "CU",
        "OF",
        "AND",
        "LENDING",
        "FUNDING",
        "GROUP",
        "USA",
        "US",
        "NATIONAL",
        "NATL",
        "ASSOCIATION",
        "ASSN",
        "TRUST",
        "FIRST",
    ]
)


@dataclass(frozen=True)
class Placement:
    on: str  # SUBJECT or OTHER
    branch: int  # BRANCH_*
    property_key: str | None = None  # the other property, branch 2

    @property
    def unverified_property(self):
        return self.branch == BRANCH_UNVERIFIED

    @property
    def title_may_be_stale(self):
        return self.branch == BRANCH_TITLE_MAY_BE_STALE


def lender_key(name):
    """The lender's distinguishing first word, or None."""
    for token in re.split(r"[^A-Z0-9]+", str(name or "").upper()):
        if token and token not in _LENDER_NOISE:
            return token
    return None


def _close(a, b, tolerance):
    try:
        a, b = float(a or 0), float(b or 0)
    except (TypeError, ValueError):
        return False
    return a > 0 and b > 0 and abs(a - b) / max(a, b) <= float(tolerance)


def place(
    lender,
    balance,
    *,
    title_liens,
    title_balance=None,
    credit_date=None,
    other_properties=(),
):
    """Where this trade is. See the module docstring for the rule.

    title_liens       the subject title's OPEN liens, dicts with lender_name and
                      recording_date; [] when the title says free and clear;
                      None when there is no usable title.
    title_balance     the title's estimated mortgage balance (title_check reads
                      the same figure).
    credit_date       the credit file's date; a lien recorded after it is a
                      loan the file cannot hold.
    other_properties  (key, [{"lender", "balance"}]) per non-primary property,
                      the open loans its own record shows.
    """
    key = lender_key(lender)
    if title_liens:
        dated = [
            lien
            for lien in title_liens
            if credit_date is None
            or lien.get("recording_date") is None
            or lien["recording_date"] <= credit_date
        ]
        if dated and (
            (key and any(lender_key(lien.get("lender_name")) == key for lien in dated))
            or _close(balance, title_balance, BALANCE_TOLERANCE_PCT)
        ):
            return Placement(SUBJECT, BRANCH_TITLE)
    if key:
        for property_key, loans in other_properties:
            if any(
                lender_key(loan.get("lender")) == key
                and _close(balance, loan.get("balance"), PREFI_BALANCE_TOLERANCE)
                for loan in loans
            ):
                return Placement(OTHER, BRANCH_OTHER_PROPERTY, property_key)
    if not title_liens:
        return Placement(SUBJECT, BRANCH_TITLE_MAY_BE_STALE)
    return Placement(SUBJECT, BRANCH_UNVERIFIED)


def subject_title(user_id):
    """(open liens, estimated mortgage balance) from the subject's title.

    (None, None) when there is no usable title: none pulled, not found, an
    error, or a record whose owner is not this client (title_facts' gate).
    """
    from sales_app.completeness.spouse_sync import USABLE_OUTCOMES
    from sales_app.models import PropertyLien, PropertyRecord

    record = PropertyRecord.objects.filter(user_id=user_id).first()
    if (
        record is None
        or record.outcome not in USABLE_OUTCOMES
        or not record.name_confirmed
    ):
        return None, None
    liens = list(
        PropertyLien.objects.filter(record=record, is_open=True).values(
            "lender_name", "recording_date"
        )
    )
    data = (
        (record.payload or {}).get("data") if isinstance(record.payload, dict) else None
    )
    return liens, (data or {}).get("estimatedMortgageBalance")


def other_properties(user_id):
    """[(address, [{"lender", "balance"}])] for the client's non-primary properties.

    The loans come from Pre-Fi's OpenLoans on each property_entries row. No
    title record is stored per other property yet (PropertyRecord is the
    subject's alone); when one is, its open liens belong in the same list.
    """
    from sales_app.models import PropertyEntry

    out = []
    for row in PropertyEntry.objects.filter(user_id=user_id, is_primary=False):
        loans = (
            (row.raw_payload or {}).get("OpenLoans")
            if isinstance(row.raw_payload, dict)
            else None
        )
        out.append(
            (
                row.address_normalized,
                [
                    {
                        "lender": loan.get("LenderName"),
                        "balance": loan.get("EstimatedBalance"),
                    }
                    for loan in (loans or [])
                    if isinstance(loan, dict)
                ],
            )
        )
    return out
