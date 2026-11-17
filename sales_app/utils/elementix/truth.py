"""Turn our own records into ground truth we can grade a vendor against.

Kept separate from cohort.py on purpose: this module decides what we CLAIM to
know, cohort.py decides what LEAVES the building. Keeping the two apart is what
makes the blindness guarantee auditable in one short file.
"""

from __future__ import annotations

IDENTITY_FIELDS = (
    "first_name",
    "last_name",
    "address",
    "city",
    "state",
    "zip_code",
)


def to_cohort_row(user: dict, lender: str | None, prefi_confirmed: bool = False) -> dict:
    """Build one gradable cohort row.

    ``lender`` is the mortgage lender we hold on financial_status. It is the
    only expectation we can grade at scale today (201k rows in prod), and it
    grades Elementix's claimed "lending relationships" rather than entity
    ownership.

    EXSTNGIMPL-299 has since added the first entity-shaped data we hold:
    ``SoftPullEntry.ownership`` marks a debt as business-held, and
    ``PropertyEntry.owner_names`` carries county vesting names. Neither is
    graded here yet, and neither should be until someone has confirmed
    ``OwnerNames`` actually carries the holding LLC on a real investor payload
    -- the PropertyEntry docstring flags that as UNCONFIRMED, and grading
    against an unverified field would score our own guess.
    """
    row = {"user_id": user["user_id"]}
    for field in IDENTITY_FIELDS:
        row[field] = user.get(field) or ""

    row["known_entities"] = [lender] if lender else []
    row["verified_emails"] = [user["email"]] if user.get("email") else []
    row["verified_phones"] = [user["phone_number"]] if user.get("phone_number") else []
    row["prefi_confirmed"] = bool(prefi_confirmed)

    return row
