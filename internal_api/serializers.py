"""Django rows and engine output as plain JSON.

Numbers are JSON numbers, never strings (Decimal -> float), dates are ISO
strings, and NaN or infinity become null because JSON has neither.
"""

import datetime
import math
from decimal import Decimal

from sales_app.completeness.selection import latest_financial_status
from sales_app.models import HouseholdMember
from sales_app.utils.zip_code import format_zip_code

# The columns the app reads and may write, per the V3 ticket
# (.scratch/django-pass-through/issues/internal-client-data-endpoints.md).
# Add a column here and to openapi.py; PATCH's rules for it live in clients.py.
USER_COLUMNS = (
    "user_id",
    "first_name",
    "middle_name",
    "last_name",
    "email",
    "phone_number",
    "birth_date",
    "address",
    "city",
    "state",
    "zip_code",
    "fico",
    "do_not_call",
)
FINANCIAL_STATUS_COLUMNS = (
    "user_id",
    "level",
    "home_market_value",
    "property_taxes",
    "purchase_date",
    "purchase_price",
    "mortgage_overall_balance",
    "mortgage_current_rate",
    "lender",
)


def jsonable(value):
    """Engine output made safe for JsonResponse, recursively."""
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(v) for v in value]
    if isinstance(value, bool) or value is None or isinstance(value, (int, str)):
        return value
    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    # Anything else the engine leaves in its dicts (a model instance, a
    # SimpleNamespace) is not a figure; say what it is rather than fail.
    return str(value)


def birth_date_out(stored):
    """YYYYMM (what the portal stores) -> YYYY-MM. Django keeps no day."""
    text = "" if stored is None else str(stored).strip()
    if len(text) == 6 and text.isdigit():
        return f"{text[:4]}-{text[4:]}"
    return text or None


def purchase_date_out(stored):
    """DD/MM/YYYY (what Edit Profile stores) -> YYYY-MM-DD; anything else as is."""
    text = "" if stored is None else str(stored).strip()
    if not text:
        return None
    try:
        return datetime.datetime.strptime(text, "%d/%m/%Y").date().isoformat()
    except ValueError:
        return text


def user_row(user):
    row = {column: getattr(user, column) for column in USER_COLUMNS}
    row["birth_date"] = birth_date_out(user.birth_date)
    row["zip_code"] = format_zip_code(user.zip_code) or None
    row["do_not_call"] = bool(user.do_not_call)
    return jsonable(row)


def financial_status_row(financial_status):
    if financial_status is None:
        return None
    row = {
        column: getattr(financial_status, column) for column in FINANCIAL_STATUS_COLUMNS
    }
    row["purchase_date"] = purchase_date_out(financial_status.purchase_date)
    # Which row this is. Read-only: PATCH always writes the newest row.
    row["financial_status_id"] = financial_status.financial_status_id
    return jsonable(row)


def households_for(user_ids):
    """{user_id: {"householdId", "memberUserIds"}} for each linked user."""
    memberships = list(
        HouseholdMember.objects.filter(user_id__in=user_ids, unlinked_at__isnull=True)
    )
    if not memberships:
        return {}
    members_by_household = {}
    for member in HouseholdMember.objects.filter(
        household_id__in={m.household_id for m in memberships},
        unlinked_at__isnull=True,
    ).order_by("user_id"):
        members_by_household.setdefault(member.household_id, []).append(member.user_id)
    return {
        m.user_id: {
            "householdId": m.household_id,
            "memberUserIds": members_by_household.get(m.household_id, []),
        }
        for m in memberships
    }


def client_rows(user, household=None):
    """{"user", "financialStatus", "household"} for one client.

    ``user`` must come with financialstatus_set prefetched (the newest row is
    picked in Python, latest_financial_status).
    """
    return {
        "user": user_row(user),
        "financialStatus": financial_status_row(latest_financial_status(user)),
        "household": household,
    }
