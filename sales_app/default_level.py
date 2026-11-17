"""The level a client gets when nobody chose one (ISA-19).

Salvador, 2026-10-20: "Always have the default settings for loan program to be
either VA or FHA cash out, then we can analyze further to offer a second lien
product."

So a missing level is filled from the client's VA EVIDENCE, never from a fixed
value:

    any VA evidence  -> LEVEL_VA_CASHOUT (1)
    none             -> LEVEL_FHA (3)

This replaces two fixed defaults that each asserted something nobody checked.
EXSTNGIMPL-337 moved the create/edit default from 1 to Conventional because 1
"told a client with no chosen type that they hold a VA loan"; Conventional in
turn is neither default program. The model default was still 1.

A home-equity second lien (level 4) is never a default -- it is the further
analysis Salvador describes, offered on top of the program. Neither is IRRRL:
it needs a current VA loan AND a rate it can lower, which a default cannot know.

VA evidence, any one of:

* credit file: financial_status.va_loan_date, a real date between the first VA
  home loan (22 Jun 1944) and today. On the 1,420 clients whose title names
  loan types, a VA date was confirmed by a VA lien on title 93% of the time.
* title: a VA lien anywhere on the client's PropertyRecord payload -- current
  OR historical. Eligibility is "has used the benefit", and a veteran who
  refinanced out of a VA loan still has it.
* soft pull: a mortgage tradeline whose subcategory is VA ("va_...").

The absence of all three is NOT proof the client is not a veteran: 64% of
title-checked clients with no VA date still had a VA lien on title. FHA is the
rule for "no evidence yet"; title_check raises its loan-type finding when a
later title fetch shows VA, and the rep switches with "Use title".

A rep's choice always wins: callers use this only where no level exists.
"""

import datetime
import re
from dataclasses import dataclass
from typing import Optional

from sales_app.client_types import LEVEL_FHA, LEVEL_VA_CASHOUT
from sales_app.completeness.deed import _mortgage_entries, _root_data, read_path
from sales_app.title_check import _loan_type

VA_FIRST_DAY = datetime.date(1944, 6, 22)
MORTGAGE_HISTORY_PATH = "mortgageHistory"
VA_SOFT_PULL_SUBCATEGORY_PREFIX = "va_"

EVIDENCE_VA_LOAN_DATE = "va_loan_date"
EVIDENCE_TITLE = "title"
EVIDENCE_SOFT_PULL = "soft_pull"
EVIDENCE_NONE = "none"


@dataclass(frozen=True)
class DefaultLevel:
    level: int
    evidence: str  # one of the EVIDENCE_* names
    detail: str  # what a person reads in the audit note


def parse_va_loan_date(value) -> Optional[datetime.date]:
    """A stored or posted VA loan date as a date, or None when it is not one.

    Accepts the shapes the column holds -- YYYYMMDD, the float-style
    "YYYYMMDD.0" tail an earlier import left, YYYY-MM-DD -- and the edit
    form's MM/DD/YYYY, in case a caller hands over a value before
    extract_financial_status_data has converted it.
    """
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        if "/" in raw:
            return datetime.datetime.strptime(raw, "%m/%d/%Y").date()
        digits = raw.split(".")[0].replace("-", "")
        if not re.fullmatch(r"\d{8}", digits):
            return None
        return datetime.date(int(digits[:4]), int(digits[4:6]), int(digits[6:]))
    except ValueError:
        return None


def valid_va_loan_date(
    value, today: Optional[datetime.date] = None
) -> Optional[datetime.date]:
    """The VA loan date when it can be real: on or after 22 Jun 1944, not in the future."""
    parsed = parse_va_loan_date(value)
    today = today or datetime.date.today()
    if parsed is None or not VA_FIRST_DAY <= parsed <= today:
        return None
    return parsed


def title_shows_va(payload) -> bool:
    """True when any recorded lien on the title, current or past, is a VA loan."""
    history = read_path(_root_data(payload), MORTGAGE_HISTORY_PATH)
    entries = _mortgage_entries(payload) + [
        entry
        for entry in (history if isinstance(history, list) else [])
        if isinstance(entry, dict)
    ]
    return any(_loan_type(entry) == "VA" for entry in entries)


def decide_default_level(
    va_loan_date=None,
    title_payload=None,
    soft_pull_va: bool = False,
    today: Optional[datetime.date] = None,
) -> DefaultLevel:
    """The rule itself, on evidence already in hand. Touches no database."""
    va_date = valid_va_loan_date(va_loan_date, today)
    if va_date is not None:
        return DefaultLevel(
            LEVEL_VA_CASHOUT,
            EVIDENCE_VA_LOAN_DATE,
            f"credit file VA loan date {va_date.isoformat()}",
        )
    if title_payload is not None and title_shows_va(title_payload):
        return DefaultLevel(
            LEVEL_VA_CASHOUT, EVIDENCE_TITLE, "VA lien on the title record"
        )
    if soft_pull_va:
        return DefaultLevel(
            LEVEL_VA_CASHOUT,
            EVIDENCE_SOFT_PULL,
            "VA mortgage tradeline on the soft pull",
        )
    return DefaultLevel(
        LEVEL_FHA, EVIDENCE_NONE, "no VA evidence (VA date, title or soft pull)"
    )


def title_payload_for(user_id):
    """The client's title payload when the fetch found the property, else None."""
    from sales_app.models import PropertyRecord

    record = (
        PropertyRecord.objects.filter(
            user_id=user_id, outcome=PropertyRecord.Outcome.HIT
        )
        .only("payload")
        .first()
    )
    return record.payload if record else None


def soft_pull_shows_va(user_id) -> bool:
    from sales_app.models import SoftPullEntry

    return SoftPullEntry.objects.filter(
        user_id=user_id,
        category=SoftPullEntry.Category.MORTGAGE,
        subcategory__istartswith=VA_SOFT_PULL_SUBCATEGORY_PREFIX,
    ).exists()


def default_level(
    va_loan_date=None, user_id=None, today: Optional[datetime.date] = None
) -> DefaultLevel:
    """The default for one client: the VA date first, then their title and soft pull.

    `user_id` may be None for a client being created, who has neither yet.
    """
    if valid_va_loan_date(va_loan_date, today) is not None or user_id is None:
        return decide_default_level(va_loan_date=va_loan_date, today=today)
    return decide_default_level(
        va_loan_date=va_loan_date,
        title_payload=title_payload_for(user_id),
        soft_pull_va=soft_pull_shows_va(user_id),
        today=today,
    )
